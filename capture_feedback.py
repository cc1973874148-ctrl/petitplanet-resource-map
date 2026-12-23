"""Small, local capture reports. Never echo an exception or a game identifier."""
import math

VERSION = "1.1.1.1"
EDITION = "yueying-" + VERSION

# Only display text from this table and validated numbers. Diagnostic logs can
# contain account IDs, full paths, stack traces and data from the game.
_REASONS = {
    "commit_limit": "Windows 提交额度不足。先关闭占用大的程序，检查“已提交”和页面文件所在盘的空间。",
    "system_resources": "Windows 系统资源不足。先关闭多余程序，单凭此错误无法判断是哪种资源不足。",
    "process_memory": "抓取程序分配内存失败。请先释放内存，再手动尝试。",
    "permission": "Windows 拒绝了这次操作。请核对下方的失败阶段，避免连续重试。",
    "game_missing": "未找到运行中的游戏。请先进入自己的星球，待场景加载完成再试。",
    "game_multiple": "检测到多个游戏实例。请确认只保留要查看的游戏窗口。",
    "game_changed": "游戏进程已变化。进入星球后再试。",
    "not_ready": "没有取得地图数据。请等待场景加载完成，核对启动器所选区服。",
    "audit": "游戏数据校验失败。请核对区服和游戏版本，暂时保留上次成功的地图。",
    "snapshot": "Windows 未能创建快照。请查看下方错误码，避免连续尝试。",
    "timeout": "抓取超时。请确认游戏已经加载完成，暂时保留上次成功的地图。",
    "disk": "保存地图的磁盘空间不足。请先释放磁盘空间。",
    "files": "无法读写地图文件。请将整个 ZIP 解压到单独的可写目录，关闭旧版再打开。",
    "runtime": "缺少运行组件或组件加载失败。请将整个 ZIP 重新解压到新目录。",
    "other": "这次抓取没有完成。请核对游戏是否进入星球，必要时复制下方信息反馈。",
}
_PAUSE = frozenset(_REASONS) - {"not_ready", "game_missing", "timeout", "other"}
_PHASES = {
    "init": "初始化", "open_target": "打开游戏", "identity_check": "核对进程",
    "pss_create": "创建快照", "pss_query": "查询快照", "pss_claim": "取得快照",
    "pss_ready": "解析快照", "pss_release_failed": "释放快照",
    "audit": "校验数据", "save": "保存数据", "capture": "抓取", "codex": "读取图鉴",
    "terrain": "生成地形", "files": "读写文件", "launch": "启动抓取程序",
}
_TRIGGERS = {"manual": "单次抓取", "hotkey": "快捷键抓取", "auto": "持续抓取", "codex": "图鉴抓取"}
_DENIED = {
    "open_target": "Windows 拒绝访问游戏进程。请回到启动器，核对地图和游戏的运行权限。权限一致仍被拒绝时，请停止重试，不要关闭安全防护。",
    "identity_check": "Windows 拒绝核对游戏进程。请停止重试，不要关闭安全防护。",
    "launch": "Windows 拒绝启动抓取程序。请检查程序来源及系统安全记录，不要关闭安全防护。",
}


def _number(value):
    return (type(value) in (float, int) and 0 <= value <= 2**63 and math.isfinite(value))


def _dict(value):
    return value if isinstance(value, dict) else {}


def _memory_lines(sample, when):
    sys = _dict(_dict(sample).get("system"))
    mem = _dict(sys.get("performance"))
    free = mem.get("physical_avail", sys.get("physical_avail"))
    used, limit = mem.get("commit_total"), mem.get("commit_limit")
    lines = []
    if _number(free):
        lines.append(f"{when}物理可用 {free / 2**30:.2f} GiB")
    if _number(used) and _number(limit) and 0 < limit and used <= limit:
        lines.append(f"{when}已提交 {used / 2**30:.2f} / {limit / 2**30:.2f} GiB，余量 {(limit-used) / 2**30:.2f} GiB")
    disk = _dict(sys.get("system_disk")).get("free")
    if _number(disk):
        lines.append(f"{when}系统盘可用 {disk / 2**30:.2f} GiB")
    return lines


def _category(exc, category, code, stage):
    text = str(exc)
    if code == 1455:
        return "commit_limit"
    if code == 1450:
        return "system_resources"
    if code in (8, 14) or isinstance(exc, MemoryError) or category == "process_memory":
        return "process_memory"
    if code in (112, 39) or category == "disk" or isinstance(exc, OSError) and exc.errno == 28:
        return "disk"
    if (category == "files" or isinstance(exc, FileNotFoundError) or
            stage in ("save", "files") or code in (32, 33)):
        return "files"
    if code == 5 or isinstance(exc, PermissionError) or category == "permission":
        return "permission"
    if "PetitPlanet.exe is not running" in text:
        return "game_missing"
    if "Multiple PetitPlanet.exe processes" in text:
        return "game_multiple"
    if "process identity changed" in text:
        return "game_changed"
    if "snapshot produced no state" in text:
        return "not_ready"
    if any(term in text for term in ("ModuleNotFoundError", "DLL load failed", "No module named", "ImportError")):
        return "runtime"
    if stage == "audit":
        return "audit"
    if category in _REASONS and category != "other":
        return category
    if "PssCaptureSnapshot" in text:
        return "snapshot"
    return "other"


def _phase(exc, stage):
    if not isinstance(stage, str) or stage not in _PHASES:
        stage = "capture"
    if stage == "save" or getattr(exc, "capture_stage", None) == "save":
        return "save"
    if isinstance(exc, OSError) and exc.filename is not None:
        return "files"
    phase = getattr(exc, "phase", None)
    if isinstance(phase, str) and phase in _PHASES:
        stage = phase
    # Cleanup can change LAST_PHASE before the worker reports a PSS error.
    if stage not in ("files", "save", "launch", "terrain", "audit"):
        if "PssCaptureSnapshot" in str(exc):
            return "pss_create"
        if "PssQuerySnapshot" in str(exc):
            return "pss_claim" if "clone handle claim" in str(exc) else "pss_query"
    return stage


def describe(exc, info, *, stage, trigger, before=None, failure=None):
    """Derive display-only data from this attempt. Never read old log files."""
    code = info.get("code")
    if type(code) is not int or not (0 < code < 2**32):
        code = None
    stage = _phase(exc, stage)
    category = _category(exc, info.get("category"), code, stage)
    phase = _PHASES[stage]
    source = _TRIGGERS.get(trigger, "抓取")
    details = f"yueying维护版 v{VERSION} · {source}\n{phase}"
    if code and f"[Errno {code}]" in str(exc) and not getattr(exc, "winerror", None):
        details += f" · Errno {code}"
    else:
        details += f" · 错误码 {code}" if code else " · 无系统错误码"
    message = _REASONS[category]
    if category == "permission":
        if stage.startswith("pss_"):
            message = f"Windows 拒绝{phase}。请停止重试，不要关闭安全防护。"
        else:
            message = _DENIED.get(stage, message)
    elif category == "files" and trigger == "codex":
        message = "无法读写图鉴文件。请检查程序目录是否可写、文件是否被占用。"
    facts = []
    if category not in ("permission", "files"):
        facts = _memory_lines(before, "抓取前") or _memory_lines(failure, "失败时")
    summary = "\n".join([message, details, *facts])
    return {
        "error": message, "error_summary": summary, "error_phase": stage,
        "error_category": category, "error_code": code,
        "error_kind": category, "pause_auto": category in _PAUSE,
    }
