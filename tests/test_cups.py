from pathlib import Path

import pytest
from conftest import make_config

from lanprint import printing
from lanprint.printing import PrintError, cancel_job, clear_jobs, delete_job, printer_status, recent_jobs, submit


def test_recent_jobs_requests_job_id_and_normalizes_reasons(fake_cups):
    fake_cups["jobs"] = {
        1: {"job-id": 1, "job-name": "a.pdf", "job-state": 9, "job-state-reasons": "job-completed-successfully",
            "time-at-creation": 100, "job-impressions-completed": 2, "job-k-octets": 3},
        2: {"job-id": 2, "job-name": "b.pdf", "job-state": 5,
            "job-state-reasons": ["job-printing", "job-fetchable"], "time-at-creation": 200},
    }
    printing.remember(2, "192.168.110.23")
    printing.remember(3, "192.168.110.99")

    jobs = recent_jobs()

    assert "job-id" in fake_cups["jobs_query"]["requested_attributes"]
    assert [job["id"] for job in jobs] == [2, 1]
    assert jobs[0]["reasons"] == ["job-printing", "job-fetchable"]
    assert jobs[0]["client"] == "192.168.110.23"
    assert jobs[0]["state_label"] == "打印中"
    assert jobs[0]["badge"] == "run"
    assert jobs[1] == {
        "id": 1, "title": "a.pdf", "state": 9, "state_label": "已完成", "badge": "ok",
        "reasons": ["job-completed-successfully"], "message": "", "pages": 2, "created": 100,
        "size": 3 * 1024, "client": "",
    }
    # 任务 3 已经不在 CUPS 里，它附带的来源信息也一并清掉；任务 2 还在，保留
    assert printing.lookup(3) == {}
    assert printing.lookup(2) == {"client": "192.168.110.23"}


def test_printer_status_handles_list_valued_reasons(fake_cups, monkeypatch):
    fake_cups["printer"] = {
        "printer-state": 5, "printer-state-reasons": ["media-empty", "offline"],
        "printer-state-message": "", "printer-info": "HP Laser 105a (USB)", "printer-is-accepting-jobs": True,
    }
    monkeypatch.setattr(printing, "usb_printer_present", lambda: True)

    assert printer_status("queue") == {
        "name": "queue", "label": "HP Laser 105a (USB)", "state": 5, "state_label": "已停止", "badge": "bad",
        "reasons": ["media-empty", "offline"], "message": "", "accepting": True, "usb_present": True,
    }


def test_printer_status_drops_the_none_reason(fake_cups):
    fake_cups["printer"] = {"printer-state": 3, "printer-state-reasons": ["none"]}

    assert printer_status(None)["reasons"] == []
    assert printer_status(None)["badge"] == "ok"


def fake_usb_tree(root, device_class="07"):
    """装一个最小的 USB 设备树：一台指定类别的设备。"""
    interface = root / "1-1.0"
    interface.mkdir(parents=True)
    (interface / "bInterfaceClass").write_text(device_class)


def test_usb_presence_is_reported_when_the_cable_is_pulled(fake_cups, monkeypatch, tmp_path):
    # 队列是配置，拔了线 CUPS 照样显示“空闲”；网页要按 USB 总线的实情提示
    fake_cups["printer"] = {"printer-state": 3, "printer-state-reasons": ["none"], "printer-info": "HP Laser 105a (USB)"}
    monkeypatch.setattr(printing, "usb_printer_present", lambda: False)

    status = printer_status("queue")

    assert status["reasons"] == ["usb-absent"] and status["usb_present"] is False


def test_usb_presence_detected_on_the_bus(tmp_path):
    fake_usb_tree(tmp_path)
    assert printing.usb_printer_present(root=tmp_path) is True

    # USB 树上没有打印机类（07）设备时不算
    empty = tmp_path / "empty"
    empty.mkdir()
    assert printing.usb_printer_present(root=empty) is False

    fake_usb_tree(tmp_path / "storage", device_class="08")
    assert printing.usb_printer_present(root=tmp_path / "storage") is False


def test_usb_presence_unknown_without_the_usb_tree(tmp_path):
    # 读不到 USB 设备树的环境（非 Linux）不做判断
    assert printing.usb_printer_present(root=tmp_path / "nonexistent") is None


@pytest.mark.parametrize(
    "message",
    [
        "cfFilterChain: ghostscript (PID 1317968) exited with no errors.",
        "Processing page 1...",
        "Started filter /usr/lib/cups/filter/pdftopdf (PID 1)",
        "Sending data to printer.",
        "Print file was successfully transmitted to printer.",
        "Ready to print.",
        "Job 21 completed.",
    ],
)
def test_printer_status_hides_normal_filter_log_messages(fake_cups, message):
    fake_cups["printer"] = {"printer-state": 4, "printer-state-reasons": ["none"],
                            "printer-state-message": message}

    assert printer_status(None)["message"] == ""


def test_printer_status_keeps_real_errors(fake_cups):
    fake_cups["printer"] = {"printer-state": 5, "printer-state-reasons": ["cups-filter-failed"],
                            "printer-state-message": "Filter failed"}

    assert printer_status(None)["message"] == "Filter failed"


def test_printer_status_reports_missing_queue(fake_cups):
    with pytest.raises(PrintError) as exc:
        printer_status("nope")
    assert exc.value.status == 503


def test_submit_passes_title_and_options_to_cups(fake_cups, tmp_path):
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF-1.7")

    assert submit(doc, "报表.pdf", {"copies": "2", "page-ranges": "1-3"}, "queue") == 99
    assert fake_cups["printed"] == {
        "printer": "queue", "filename": str(doc), "title": "报表.pdf", "options": {"copies": "2", "page-ranges": "1-3"},
    }


def test_cancel_unknown_job_is_reported_as_not_found(fake_cups):
    with pytest.raises(PrintError) as exc:
        cancel_job(123)
    assert (exc.value.status, str(exc.value)) == (404, "任务不存在或已经结束")


def test_delete_job_purges_the_record(fake_cups):
    fake_cups["jobs"] = {7: {"job-id": 7, "job-state": 9}}

    delete_job(7)

    assert fake_cups["cancelled"] == [(7, True)]
    assert 7 not in fake_cups["jobs"]


def test_clear_jobs_removes_every_record(fake_cups):
    fake_cups["jobs"] = {1: {"job-id": 1}, 2: {"job-id": 2}, 3: {"job-id": 3}}
    printing.remember(1, "10.0.0.1")

    assert clear_jobs() == 3
    assert fake_cups["jobs"] == {}
    assert printing.lookup(1) == {}


def test_cups_unreachable_is_reported(fake_cups):
    fake_cups["down"] = True
    with pytest.raises(PrintError) as exc:
        recent_jobs()
    assert exc.value.status == 503
