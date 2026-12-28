import importlib.util
from pathlib import Path

PATH = Path(__file__).parent.parent / ".claude/skills/dependencies/dependencies.py"
spec = importlib.util.spec_from_file_location("dependencies", PATH)
dependencies = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dependencies)

OLD = '''
class Client:
    ws_path: str = "/old"

    async def events(self):
        """Old words."""
        return await self.get("events")  # a comment

    def other(self):
        pass
'''


def versions(monkeypatch, old, new):
    monkeypatch.setattr(dependencies, "WATCHED", {"api.py": ["events", "ws_path"]})
    monkeypatch.setattr(dependencies, "fetch", lambda url: (url, old if "/v1/" in url else new))
    return dependencies.api_diff("1", "2")


def test_only_code_we_follow_counts(monkeypatch):
    new = OLD.replace("Old words", "New words").replace("a comment", "another").replace("pass", "return 1")
    assert versions(monkeypatch, OLD, new) == ([], [])


def test_changed_and_missing_parts_are_reported(monkeypatch):
    diff, missing = versions(monkeypatch, OLD, OLD.replace("/old", "/new").replace("def events", "def get_events"))
    assert "+ws_path: str = '/new'" in diff
    assert missing == ["api.py: events"]


def test_oldest_version_without_vulnerabilities():
    assert dependencies.fixed_in([]) == ""
    assert dependencies.fixed_in([{"fixed_in": ["3.9.4", "3.10.2"]}, {"fixed_in": ["3.9.10"]}]) == "3.9.10"
    assert dependencies.fixed_in([{"fixed_in": []}]) == "?"
    assert dependencies.fixed_in([{"fixed_in": [], "withdrawn": "2026-01-01"}]) == ""
