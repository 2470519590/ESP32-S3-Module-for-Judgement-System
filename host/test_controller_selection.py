"""Run the production C selector on Windows: conda run -n py310 python host/test_controller_selection.py."""
import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ControllerSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = os.environ.get("HOST_CLANG_CL") or shutil.which("clang-cl")
        fallback = Path("E:/tool/clang+llvm-18.1.8-x86_64-pc-windows-msvc")
        if not compiler:
            compiler = next(fallback.rglob("clang-cl.exe"), None)
        linker = os.environ.get("HOST_LLD") or shutil.which("lld")
        if not linker:
            linker = next(Path("C:/Espressif/tools/esp-clang").rglob("lld.exe"), None)
        if not compiler or not linker:
            raise RuntimeError("Set HOST_CLANG_CL and HOST_LLD to native Windows LLVM tools")
        output = ROOT / "build" / "host_selection_tests"
        output.mkdir(parents=True, exist_ok=True)
        obj = output / "selection.obj"
        dll = output / "selection.dll"
        subprocess.run([str(compiler), "/c", "/GS-", "/clang:-ffreestanding",
                        "/clang:-fno-builtin", "/W4", "/WX",
                        str(ROOT / "host/test_controller_selection.c"), f"/Fo{obj}"], check=True)
        subprocess.run([str(linker), "-flavor", "link", "/dll", "/noentry", "/nodefaultlib",
                        f"/out:{dll}", str(obj)], check=True)
        cls.lib = ctypes.CDLL(str(dll))
        cls.lib.test_list.argtypes = [ctypes.c_char_p, ctypes.c_size_t]

    def test_selection_and_cooldown(self):
        self.assertEqual(self.lib.test_selection(), 0)

    def test_shipped_whitelist(self):
        text = (ROOT / "docs/手柄名单.txt").read_bytes()
        self.assertEqual(self.lib.test_list(text, len(text)), 9)


if __name__ == "__main__":
    unittest.main(verbosity=2)
