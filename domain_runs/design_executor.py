"""Single-owner design execution and explicit startup recovery — DR-152."""
import logging
import os
import threading
from pathlib import Path

from file_lock import fcntl
from .robotics_design_service import DesignService

_LOG = logging.getLogger(__name__)


class DesignExecutor:
    def __init__(self, root):
        self.root = Path(root)
        self.service = DesignService(root)
        from .robotics_application_service import ApplicationService
        self.application = ApplicationService(root)
        self.stop_event = threading.Event()
        self.thread = None
        self._lifecycle = threading.Lock()
        self.retry_seconds = .5              # 出错后首次重试的等待;连续出错时翻倍,封顶 30 秒
        self.stalled = False                 # 连续多次失败(如启动对账始终失败)时为 True,健康检查据此报告

    @property
    def alive(self):
        """线程是否仍在调度;供能力/健康检查如实反映后台是否可用。"""
        return self.thread is not None and self.thread.is_alive()

    def start(self):
        if fcntl is None:
            _LOG.warning("当前系统没有文件锁，不启动机器人设计的后台执行")
            return
        with self._lifecycle:
            self._start()

    def _start(self):
        self.thread = threading.Thread(target=self.serve, daemon=True, name='robotics-design-executor')
        self.thread.start()

    def ensure(self):
        """线程意外退出且未被要求停止时重新拉起,避免提交后永远排队。加锁:两个并发请求不能各拉起一个线程。"""
        with self._lifecycle:
            if self.thread is not None and not self.thread.is_alive() and not self.stop_event.is_set():
                _LOG.error('设计执行线程已退出，正在重新启动')
                self._start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=10)

    def recover(self):
        """只有独占执行权的宿主调用:此时任何 running 的设计/适配运行都无人执行。"""
        self.service.recover_interrupted()
        self.application.recover_interrupted()

    def _step(self):
        run = self.service.claim_next()
        if run:
            self.service.execute(run['run_id'])
            return True
        adaptation = self.application.claim_next()
        if adaptation:
            self.application.execute(adaptation['run_id'])
            return True
        return False

    def serve(self):
        fd = None
        # 启动恢复与每次异常后的对账都在循环内:一次存储抖动不会让线程退出。
        pending_recovery = True
        failures = 0
        try:
            while not self.stop_event.is_set():
                try:
                    if fd is None:
                        fd = os.open(self.root / '.design-executor.lock',
                                     os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
                        try:
                            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            os.close(fd)
                            fd = None
                            self.stop_event.wait(.1)
                            continue
                    if pending_recovery:
                        self.recover()
                        pending_recovery = False
                    if not self._step():
                        self.stop_event.wait(.1)
                    failures = 0
                    self.stalled = False
                except Exception:
                    _LOG.exception('设计运行执行失败，等待恢复')
                    # 失败的运行可能停在 running:下一轮先对账,再领取新任务。
                    pending_recovery = True
                    failures += 1
                    # 连续失败说明不是瞬时抖动(如对账总是失败):如实报告队列停滞,重试间隔逐步拉长,不刷屏
                    self.stalled = failures >= 5
                    self.stop_event.wait(min(30.0, self.retry_seconds * 2 ** min(failures - 1, 6)))
        finally:
            if fd is not None:
                os.close(fd)
