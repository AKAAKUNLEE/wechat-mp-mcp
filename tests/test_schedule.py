"""计划任务 XML 单测：不注册、不调 schtasks，只校验命令能否被正确拼出来。"""

from wechat_mp_mcp import daily
from wechat_mp_mcp.service import _task_xml


def test_task_xml_execs_python_directly():
    """程序路径含空格时不能再套 cmd.exe：<Command> 必须是 python.exe 全路径。"""
    exe, args = daily._task_exe_args(["daily-gen"])
    xml = _task_xml("t", "06:00", args, r"C:\repo", exe=exe)
    assert "<Command>cmd.exe</Command>" not in xml
    assert f"<Command>{exe}</Command>" in xml
    assert "<Arguments>-c " in xml
    # 脚本串里的双引号被实体化，否则 XML 不合法
    assert "&quot;" in xml


def test_task_xml_is_well_formed():
    import xml.etree.ElementTree as ET

    exe, args = daily._task_exe_args(["daily", "--publish", "--only", "all"])
    xml = _task_xml("t", "07:00", args, r"C:\repo", exe=exe)
    root = ET.fromstring(xml)
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    assert root.findtext(".//t:Command", namespaces=ns) == exe
    assert root.findtext(".//t:Arguments", namespaces=ns).startswith("-c ")
    assert root.findtext(".//t:WorkingDirectory", namespaces=ns) == r"C:\repo"


def test_legacy_task_xml_still_uses_cmd():
    """老调用方式（没有 exe）保持 cmd.exe /c，避免破坏既有 behavior。"""
    xml = _task_xml("t", "09:00", "python -V", r"C:\repo")
    assert "<Command>cmd.exe</Command>" in xml
    assert "<Arguments>/c python -V</Arguments>" in xml


def test_task_exe_args_no_backslash_escaping():
    """-c 脚本串用 / 拼路径，避免 Windows 反斜杠在 JSON/XML 里被重复转义。"""
    exe, args = daily._task_exe_args(["daily-gen"])
    assert "\\\\" not in args
    assert "main(['daily-gen'])" in args
