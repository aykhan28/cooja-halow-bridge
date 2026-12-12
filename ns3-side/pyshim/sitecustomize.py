"""Python 3.11+ compatibility patches for legacy waf (1.8.19). Loaded only via scripts/waf.sh PYTHONPATH.

- open(..., 'rU'): 'U' mode was removed in Python 3.11; dropped since its behavior is already the default.
"""
import builtins
import io

_open = builtins.open


def _compat_open(file, mode="r", *args, **kwargs):
    if isinstance(mode, str) and "U" in mode:
        mode = mode.replace("U", "") or "r"
    return _open(file, mode, *args, **kwargs)


builtins.open = _compat_open
io.open = _compat_open
