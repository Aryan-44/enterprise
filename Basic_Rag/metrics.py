import ctypes
import gc


def release_memory():
    """Collect garbage and hand freed memory back to the system. Python's allocator
    otherwise keeps it, so a big job's memory stays counted against the instance."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)  # Linux (Render); elsewhere a no-op
    except (OSError, AttributeError):
        pass


def memory_usage():
    """This process's current and peak resident memory in MB, or None where unavailable."""
    try:
        # Linux (Render): VmRSS is the current resident set, VmHWM its peak since start.
        values = {}
        with open("/proc/self/status", encoding="ascii") as status:
            for line in status:
                name, _, value = line.partition(":")
                if name in {"VmRSS", "VmHWM"}:
                    values[name] = round(int(value.split()[0]) / 1024)
        return {"rss_mb": values.get("VmRSS"), "peak_mb": values.get("VmHWM")}
    except OSError:
        pass
    try:
        import psutil  # optional, for local development on other systems

        info = psutil.Process().memory_info()
        peak = getattr(info, "peak_wset", None)
        return {"rss_mb": round(info.rss / 2**20), "peak_mb": round(peak / 2**20) if peak else None}
    except ImportError:
        return {"rss_mb": None, "peak_mb": None}
