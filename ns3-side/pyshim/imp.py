"""Python 3.12+ için minimal `imp` shim'i (waf 1.8.19 yalnızca imp.new_module kullanır)."""
import types


def new_module(name):
    return types.ModuleType(name)
