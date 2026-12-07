"""测试公用的假 pycups 模块和配置构造函数。"""
import types

import pytest

from lanprint import auth, printing
from lanprint.config import Config


class FakeIPPError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.args = (status, message)


class FakeConnection:
    def __init__(self, state):
        self.state = state

    def getDefault(self):
        return "queue"

    def getPrinters(self):
        if self.state.get("down"):
            raise RuntimeError("connection refused")
        return {"queue": self.state.get("printer", {})}

    def getJobs(self, which_jobs, my_jobs, limit=-1, first_job_id=-1, requested_attributes=None):
        if self.state.get("down"):
            raise RuntimeError("connection refused")
        self.state["jobs_query"] = dict(which_jobs=which_jobs, my_jobs=my_jobs, requested_attributes=requested_attributes)
        # 模仿 pycups：请求的属性里没有 job-id 时，一条结果都拿不到
        if "job-id" not in (requested_attributes or []):
            return {}
        return {
            job_id: {key: value for key, value in attrs.items() if key in requested_attributes}
            for job_id, attrs in self.state.get("jobs", {}).items()
        }

    def printFile(self, printer, filename, title, options):
        if self.state.get("down"):
            raise RuntimeError("connection refused")
        self.state["printed"] = dict(printer=printer, filename=filename, title=title, options=options)
        return 99

    def cancelJob(self, job_id, purge_job=False):
        if job_id not in self.state.get("jobs", {}):
            raise FakeIPPError(0x0406, "not found")
        self.state.setdefault("cancelled", []).append((job_id, purge_job))
        if purge_job:
            del self.state["jobs"][job_id]


@pytest.fixture(autouse=True)
def fast_password_hashing(monkeypatch):
    monkeypatch.setattr(auth, "PBKDF2_ITERATIONS", 1000)


@pytest.fixture
def fake_cups(monkeypatch):
    state = {}
    module = types.ModuleType("cups")
    module.IPPError = FakeIPPError
    module.IPP_NOT_FOUND = 0x0406
    module.IPP_FORBIDDEN = 0x0403
    module.IPP_NOT_AUTHORIZED = 0x0402
    module.Connection = lambda: FakeConnection(state)
    monkeypatch.setattr(printing, "cups", module)
    printing._job_meta.clear()
    auth.forget_access_passwords()
    return state


def make_config(tmp_path, **overrides):
    values = dict(
        printer="queue", state_dir=tmp_path / "state", spool_dir=tmp_path / "spool", max_file_mb=5,
        access_code="", access_hint="", admin_password="admin-pw", office_timeout=5,
    )
    values.update(overrides)
    return Config(**values)
