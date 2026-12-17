"""Process-local, content-addressed LRU for deterministic validation results.

校验结果只取决于输入字节(及规则摘要、模式、任务范围),所以按内容摘要缓存是安全的:
同一摘要永远得到同一结论。只缓存成功结果;失败每次都重新校验并给出原始诊断。
缓存只在本进程内,有条目数与字节数上限,不落盘、不跨进程。
"""
from collections import OrderedDict
import threading


class ContentCache:
    def __init__(self, max_entries, max_bytes):
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self._items, self._bytes, self._lock = OrderedDict(), 0, threading.Lock()
        self.hits = self.misses = 0

    def get(self, key):
        with self._lock:
            found = self._items.get(key)
            if found is None:
                self.misses += 1
                return None
            self._items.move_to_end(key)
            self.hits += 1
            return found[0]

    def put(self, key, value, size):
        if size > self.max_bytes:
            return  # 单个超大结果不进缓存,避免挤掉其余条目。
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._bytes -= old[1]
            self._items[key] = (value, size)
            self._bytes += size
            while len(self._items) > self.max_entries or self._bytes > self.max_bytes:
                _, (_, freed) = self._items.popitem(last=False)
                self._bytes -= freed

    def clear(self):
        with self._lock:
            self._items.clear()
            self._bytes = 0

    def __len__(self):
        return len(self._items)
