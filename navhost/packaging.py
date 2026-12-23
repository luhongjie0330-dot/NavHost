"""协议专用 EXE 打包支持：校验名称/版本、生成版本资源与 PyInstaller 参数。"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .models import ProtocolDef, ProtocolError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_exe_name(name: str) -> str:
    """清理用户自定义的 exe 文件名（不含扩展名）。"""
    cleaned = INVALID_NAME_CHARS.sub("_", name.strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        raise ValueError("EXE 文件名不能为空")
    if cleaned.upper() in WIN_RESERVED:
        cleaned = f"{cleaned}_tool"
    return cleaned


def normalize_version(text: str) -> str:
    """校验版本号：1~4 段非负整数（可带前缀 v），返回标准写法。"""
    raw = text.strip()
    if raw[:1] in ("v", "V"):
        raw = raw[1:]
    if not raw:
        raise ValueError("版本号不能为空，例如 1.0.0")
    parts = raw.split(".")
    if not 1 <= len(parts) <= 4 or any(not p.isdigit() for p in parts):
        raise ValueError("版本号格式应为 1~4 段数字，例如 1.0.0 或 1.2.3.4")
    numbers = [int(p) for p in parts]
    if any(n > 65535 for n in numbers):
        raise ValueError("版本号每段不能超过 65535")
    return ".".join(str(n) for n in numbers)


def version_tuple(version: str) -> tuple[int, int, int, int]:
    parts = [int(p) for p in normalize_version(version).split(".")]
    parts += [0] * (4 - len(parts))
    return parts[0], parts[1], parts[2], parts[3]


def increment_version(version: str) -> str:
    """把版本号最后一段加一；少于三段时补齐为三段语义化版本。"""
    parts = [int(p) for p in normalize_version(version).split(".")]
    while len(parts) < 3:
        parts.append(0)
    parts[-1] += 1
    if parts[-1] > 65535:
        parts[-1] = 0
    return ".".join(str(n) for n in parts)


def default_history_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "NavHost" / "build_history.json"


def _state_path(history_path: Path) -> Path:
    return Path(history_path).with_name("build_state.json")


def load_last_output_dir(history_path: Path) -> Path | None:
    """读取上次成功构建使用的输出目录（不存在或已失效时返回 None）。"""
    try:
        data = json.loads(_state_path(history_path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    raw = data.get("last_output_dir") if isinstance(data, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    candidate = Path(raw).expanduser()
    return candidate if candidate.is_dir() else None


def record_last_output_dir(history_path: Path, output_dir: str | Path) -> None:
    """记住上次成功构建的输出目录，下次打开对话框时默认使用。"""
    path = _state_path(history_path)
    data: dict[str, str] = {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = {str(k): str(v) for k, v in loaded.items()}
    except (OSError, ValueError, TypeError):
        data = {}
    data["last_output_dir"] = str(Path(output_dir).expanduser().resolve())
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def load_build_history(path: Path) -> dict[str, str]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}


def suggest_build_version(tool_name: str, history_path: Path) -> str:
    """同名工具上次构建版本自动加一；首次构建从 1.0.0 开始。"""
    history = load_build_history(history_path)
    last = history.get(tool_name.strip())
    if not last:
        return "1.0.0"
    try:
        return increment_version(last)
    except ValueError:
        return "1.0.0"


def record_build_version(history_path: Path, tool_name: str, version: str) -> None:
    history = load_build_history(history_path)
    history[tool_name.strip()] = normalize_version(version)
    try:
        path = Path(history_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def build_version_info_text(tool_name: str, version: str, exe_name: str) -> str:
    """生成 PyInstaller --version-file 使用的 Windows 版本资源。"""
    v = normalize_version(version)
    vt = version_tuple(v)
    strings = {
        "CompanyName": tool_name,
        "FileDescription": f"{tool_name} 协议解析上位机",
        "FileVersion": v,
        "InternalName": exe_name,
        "LegalCopyright": "",
        "OriginalFilename": f"{exe_name}.exe",
        "ProductName": tool_name,
        "ProductVersion": v,
    }
    entries = ",\n".join(
        f"          StringStruct({json.dumps(key)}, {json.dumps(value, ensure_ascii=False)})"
        for key, value in strings.items()
    )
    return (
        "# -*- coding: utf-8 -*-\n"
        "VSVersionInfo(\n"
        "  ffi=FixedFileInfo(\n"
        f"    filevers={vt!r},\n"
        f"    prodvers={vt!r},\n"
        "    mask=0x3f,\n"
        "    flags=0x0,\n"
        "    OS=0x40004,\n"
        "    fileType=0x1,\n"
        "    subtype=0x0,\n"
        "    date=(0, 0)\n"
        "  ),\n"
        "  kids=[\n"
        "    StringFileInfo([\n"
        "      StringTable(\n"
        "        '080404b0',\n"
        "        [\n"
        f"{entries}\n"
        "        ]\n"
        "      )\n"
        "    ]),\n"
        "    VarFileInfo([VarStruct('Translation', [2052, 1200])])\n"
        "  ]\n"
        ")\n"
    )


@dataclass
class PreparedBuild:
    tool_name: str
    version: str
    exe_name: str
    output_dir: Path
    build_dir: Path
    protocol_file: Path
    branding_file: Path
    version_file: Path
    entry_script: Path
    work_dir: Path
    spec_dir: Path
    source_root: Path

    @property
    def exe_path(self) -> Path:
        return self.output_dir / f"{self.exe_name}.exe"

    def branding(self) -> dict[str, str]:
        return {
            "name": self.tool_name,
            "version": self.version,
            "exe_name": self.exe_name,
            "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }


def prepare_build(
    protocol: ProtocolDef,
    tool_name: str,
    version: str,
    exe_name: str,
    output_dir: str | Path,
    build_root: str | Path | None = None,
) -> PreparedBuild:
    """把协议、品牌与版本资源写入构建暂存目录，供 PyInstaller 使用。"""
    if getattr(sys, "frozen", False):
        raise RuntimeError("当前程序本身已打包，请在源码环境（python main.py）中生成新的 EXE")
    protocol.validate()
    clean_tool = tool_name.strip()
    if not clean_tool:
        raise ValueError("工具名称不能为空")
    clean_version = normalize_version(version)
    clean_exe = sanitize_exe_name(exe_name)
    out_dir = Path(output_dir).expanduser().resolve()
    if out_dir.exists() and not out_dir.is_dir():
        raise ValueError(f"输出路径不是文件夹：{out_dir}")
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"无法创建输出目录 {out_dir}：{exc}") from exc
    root = Path(build_root) if build_root else (PROJECT_ROOT / "build" / "staging")
    stamp = time.strftime("%Y%m%d_%H%M%S")
    build_dir = root / f"{clean_exe}_{stamp}_{os.getpid()}"
    embedded = build_dir / "embedded"
    embedded.mkdir(parents=True, exist_ok=True)
    protocol_file = embedded / "protocol.json"
    branding_file = embedded / "branding.json"
    version_file = build_dir / "version_info.txt"
    entry_script = build_dir / "app_entry.py"
    work_dir = build_dir / "work"
    spec_dir = build_dir / "spec"

    protocol.save(protocol_file)
    branding_data = {
        "name": clean_tool,
        "version": clean_version,
        "exe_name": clean_exe,
        "product_name": f"{clean_tool} 协议解析上位机",
    }
    branding_file.write_text(json.dumps(branding_data, ensure_ascii=False, indent=2), encoding="utf-8")
    version_file.write_text(build_version_info_text(clean_tool, clean_version, clean_exe), encoding="utf-8")
    entry_script.write_text(
        '"""自动生成的协议工具入口。"""\n'
        "import sys\n"
        "from navhost.tool_entry import run_tool\n\n"
        'if __name__ == "__main__":\n'
        "    sys.exit(run_tool())\n",
        encoding="utf-8",
    )
    return PreparedBuild(
        tool_name=clean_tool,
        version=clean_version,
        exe_name=clean_exe,
        output_dir=out_dir,
        build_dir=build_dir,
        protocol_file=protocol_file,
        branding_file=branding_file,
        version_file=version_file,
        entry_script=entry_script,
        work_dir=work_dir,
        spec_dir=spec_dir,
        source_root=PROJECT_ROOT,
    )


def build_command(prepared: PreparedBuild, python_exe: str | None = None) -> list[str]:
    """构造 PyInstaller 单文件、无控制台窗口的构建命令。"""
    py = python_exe or sys.executable
    sep = os.pathsep
    return [
        py,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--log-level=WARN",
        "--name",
        prepared.exe_name,
        "--distpath",
        str(prepared.output_dir),
        "--workpath",
        str(prepared.work_dir),
        "--specpath",
        str(prepared.spec_dir),
        "--paths",
        str(prepared.source_root),
        "--add-data",
        f"{prepared.protocol_file}{sep}embedded",
        "--add-data",
        f"{prepared.branding_file}{sep}embedded",
        "--version-file",
        str(prepared.version_file),
        str(prepared.entry_script),
    ]


def pyinstaller_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("PyInstaller") is not None


def ensure_protocol_file(path: str | Path) -> ProtocolDef:
    proto = ProtocolDef.load(Path(path))
    proto.validate()
    return proto


__all__ = [
    "ProtocolError",
    "PreparedBuild",
    "build_command",
    "build_version_info_text",
    "default_history_path",
    "ensure_protocol_file",
    "increment_version",
    "load_build_history",
    "load_last_output_dir",
    "normalize_version",
    "prepare_build",
    "pyinstaller_available",
    "record_build_version",
    "record_last_output_dir",
    "sanitize_exe_name",
    "suggest_build_version",
    "version_tuple",
]
