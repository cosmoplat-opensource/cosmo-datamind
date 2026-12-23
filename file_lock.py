"""跨平台导入 fcntl。Windows 没有这个模块:相关服务照常加载,只有真正需要文件锁的后台任务不能用。"""
try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

__all__ = ["fcntl"]
