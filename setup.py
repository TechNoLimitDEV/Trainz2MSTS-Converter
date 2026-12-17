import os
import sys
import warnings
from setuptools import Extension, setup
from setuptools.command.build_ext import build_ext


class OptionalBuildExt(build_ext):
    """Use the fast native decoder when a C++ toolchain is available."""
    def build_extension(self, ext):
        try:
            super().build_extension(ext)
        except Exception as exc:
            if os.environ.get("TRAINZ2MSTS_REQUIRE_NATIVE") == "1":
                raise
            warnings.warn(
                f"Native LZSS extension was not built ({exc}); the slower Python decoder will be used.",
                RuntimeWarning,
            )


extra_compile_args = ["/O2", "/std:c++17"] if sys.platform == "win32" else ["-O3", "-std=c++17"]

setup(
    ext_modules=[
        Extension(
            "trainz2msts._lzss_native",
            ["src/trainz2msts/_lzss_native.cpp"],
            language="c++",
            extra_compile_args=extra_compile_args,
        )
    ],
    cmdclass={"build_ext": OptionalBuildExt},
)
