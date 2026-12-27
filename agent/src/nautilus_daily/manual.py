"""Let the owner request a closed OKX day from a locally configured producer."""

import os
import subprocess
from datetime import date
from pathlib import Path

from src.config.accessor import get_env_value

from .contract import Invalid, Record, read_binding, read_day, require


def runner(binding: Record) -> Path | None:
    """Never accept a program, arguments or working directory from the request."""
    path = Path(get_env_value("VIBE_NAUTILUS_OKX_RUNNER"))
    if binding.get("mode") != "simulation" or binding.get("source_task") != "okx-perp-v2":
        return None
    return path if path.is_absolute() and path.is_file() and os.access(path, os.X_OK) else None


def prepare(root: Path, binding: Record, day: date) -> bool:
    """Earlier corrections may be ready even if today's close is blocked."""
    program = runner(binding)
    if not program or program.resolve().is_relative_to(root.resolve()):
        raise Invalid("未配置本机 OKX 日结程序")
    series = binding["series_id"]
    require(read_binding(root, series) == binding, "来源绑定已变更")
    try:
        # Verify existing evidence, but even a complete day may lack earlier books.
        read_day(root, binding, day)
    except FileNotFoundError:
        pass
    try:
        subprocess.run(
            [str(program), series, str(day)],
            env={"PATH": os.defpath, "HOME": str(Path.home())},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            check=True, timeout=900,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    read_day(root, binding, day)
    return True
