"""Select a single polarized Mitsuba variant for either Studio host."""
import os
import platform

# Homebrew LLVM is keg-only. Configure Dr.Jit before importing Mitsuba so
# direct uvicorn launches work as reliably as setup.sh/run.sh on macOS.
from .runtime_env import configure_drjit_llvm_path

configure_drjit_llvm_path()

import mitsuba as mi

# Availability in the wheel and successful initialization are separate checks.
# Sionna requires a vectorized, polarized variant.
GPU_VARIANTS = ("cuda_ad_mono_polarized", "metal_ad_mono_polarized")
_CPU_VARIANT = "llvm_ad_mono_polarized"

failures: list[str] = []
_requested_variant = os.environ.get("SRTS_MITSUBA_VARIANT")
if _requested_variant and _requested_variant not in (*GPU_VARIANTS, _CPU_VARIANT):
    raise ValueError(f"Unsupported SRTS_MITSUBA_VARIANT: {_requested_variant}")
for _candidate in ([_requested_variant] if _requested_variant else (*GPU_VARIANTS, _CPU_VARIANT)):
    if _candidate not in mi.variants():
        failures.append(f"{_candidate}: not compiled into this Mitsuba build")
        continue
    try:
        mi.set_variant(_candidate)
        break
    except Exception as exc:  # noqa: BLE001 — any init failure means "try the next one"
        reason = str(exc).strip().partition("\n")[0] or type(exc).__name__
        failures.append(f"{_candidate}: {reason}")
        print(f"[startup] Mitsuba variant {_candidate!r} unavailable: {reason}")
else:
    system = platform.system()
    if system == "Darwin":
        _llvm_help = (
            "Check the Metal initialization error above. For CPU fallback, "
            "install Homebrew LLVM with `brew install llvm` and retry."
        )
    elif system == "Windows":
        _llvm_help = (
            "For CUDA, check that your NVIDIA driver supports Mitsuba's CUDA/OptiX backend.\n"
            "For CPU fallback, install LLVM for Windows (x64) and set "
            "DRJIT_LIBLLVM_PATH to the full path of LLVM-C.dll."
        )
    else:
        _llvm_help = (
            "With no NVIDIA GPU, the CPU path needs the LLVM runtime:\n"
            "  sudo apt install llvm-runtime\n"
            "or point Dr.Jit at an existing one with DRJIT_LIBLLVM_PATH."
        )
    raise RuntimeError(
        "No usable Mitsuba variant — cannot ray-trace on this machine.\n"
        + "\n".join(f"  - {f}" for f in failures)
        + "\n\n"
        + _llvm_help
    )

print(f"[startup] Ray tracing via {mi.variant()!r}.")
