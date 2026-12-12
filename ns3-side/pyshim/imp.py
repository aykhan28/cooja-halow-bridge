"""Minimal `imp` shim for Python 3.12+ (waf 1.8.19 only uses imp.new_module)."""
import types


def new_module(name):
    return types.ModuleType(name)
