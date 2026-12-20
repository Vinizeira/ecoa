"""Update check / download / install: no network, no visible windows, no user settings.

The HTTP layer is a fake; Qt runs offscreen with a temporary INI QSettings file, so the
user's registry, installed Ecoa, %LOCALAPPDATA%\\Ecoa and ~/.ecoa are never touched.
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from ecoa.infrastructure import updater

PAYLOAD = b"MZ fake installer " * 1000
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
ASSET_URL = "https://github.com/Vinizeira/ecoa/releases/download/v0.9.0/Ecoa-Setup-0.9.0.exe"


def release(tag="v0.9.0", *, prerelease=False, draft=False, digest=f"sha256:{DIGEST}",
            url=ASSET_URL, size=len(PAYLOAD), name=None, extra_assets=()):
    version = tag.lstrip("v")
    asset = {"name": name or f"Ecoa-Setup-{version}.exe", "browser_download_url": url,
             "size": size}
    if digest is not None:
        asset["digest"] = digest
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease, "body": "notas",
            "html_url": f"https://github.com/Vinizeira/ecoa/releases/tag/{tag}",
            "assets": [*extra_assets, asset]}


class FakeHttp:
    def __init__(self, data=None, payload=PAYLOAD, error: Exception | None = None):
        self.data, self.payload, self.error = data, payload, error
        self.calls: list[str] = []

    def get_json(self, url, timeout):
        self.calls.append(url)
        if self.error is not None:
            raise self.error
        return self.data

    def stream(self, url, timeout):
        self.calls.append(url)
        if self.error is not None:
            raise self.error
        data = self.payload
        return len(data), iter([data[i:i + 4096] for i in range(0, len(data), 4096)])


# =========================================================================== versions
@pytest.mark.parametrize("candidate,current,newer", [
    ("0.1.4", "0.1.2", True),
    ("0.2.0", "0.1.9", True),
    ("0.1.10", "0.1.9", True),
    ("0.1.2", "0.1.2", False),
    ("0.1.2", "0.1.3", False),
    ("0.2", "0.2.0", False),
    ("garbage", "0.1.2", False),
])
def test_is_newer(candidate, current, newer):
    assert updater.is_newer(candidate, current) is newer


def test_check_newer_version_found():
    http = FakeHttp(release("v0.9.0"))
    info = updater.check_for_update("0.1.2", http=http)
    assert info is not None and info.version == "0.9.0"
    assert info.asset_name == "Ecoa-Setup-0.9.0.exe" and info.sha256 == DIGEST
    assert http.calls == [updater.API_URL]


@pytest.mark.parametrize("current", ["0.9.0", "1.0.0"])
def test_check_equal_or_older_is_none(current):
    assert updater.check_for_update(current, http=FakeHttp(release("v0.9.0"))) is None


def test_prerelease_and_draft_ignored():
    assert updater.check_for_update("0.1.2", http=FakeHttp(release(prerelease=True))) is None
    assert updater.check_for_update("0.1.2", http=FakeHttp(release(draft=True))) is None
    assert updater.check_for_update("0.1.2", http=FakeHttp(release("v0.9.0-rc1"))) is None


def test_skipped_version_ignored_only_for_that_version():
    assert updater.check_for_update("0.1.2", http=FakeHttp(release()), skipped="0.9.0") is None
    assert updater.check_for_update("0.1.2", http=FakeHttp(release()), skipped="0.8.0") is not None


def test_asset_selection_picks_the_setup_exe():
    other = {"name": "Ecoa-0.9.0-portable.zip", "browser_download_url": ASSET_URL, "size": 5}
    info = updater.check_for_update("0.1.2", http=FakeHttp(release(extra_assets=[other])))
    assert info is not None and info.asset_name == "Ecoa-Setup-0.9.0.exe" and info.size == len(PAYLOAD)
    assert updater.check_for_update("0.1.2", http=FakeHttp(release(name="Ecoa-Setup.exe"))) is None


def test_missing_digest_falls_back_to_size():
    info = updater.check_for_update("0.1.2", http=FakeHttp(release(digest=None)))
    assert info is not None and info.sha256 is None


@pytest.mark.parametrize("url,ok", [
    ("https://github.com/Vinizeira/ecoa/releases/download/v1/x.exe", True),
    ("https://objects.githubusercontent.com/github-production-release-asset/x", True),
    ("https://release-assets.githubusercontent.com/github-production-release-asset/x", True),
    ("https://api.github.com/repos/Vinizeira/ecoa/releases/latest", True),
    ("http://github.com/Vinizeira/ecoa/releases/download/v1/x.exe", False),
    ("https://github.com.evil.example/x.exe", False),
    ("https://evil.example/github.com/x.exe", False),
    ("https://github.com:8443/x.exe", False),
    ("file:///C:/x.exe", False),
    ("", False),
])
def test_url_allowlist(url, ok):
    assert updater.is_allowed_url(url) is ok


def test_release_with_disallowed_asset_url_is_ignored():
    http = FakeHttp(release(url="https://evil.example/Ecoa-Setup-0.9.0.exe"))
    assert updater.check_for_update("0.1.2", http=http) is None


def test_offline_failure_is_silent(caplog):
    http = FakeHttp(error=OSError("network unreachable"))
    assert updater.check_for_update("0.1.2", http=http) is None
    with pytest.raises(updater.UpdateError):
        updater.check_for_update("0.1.2", http=http, raise_errors=True)


def test_malformed_answer_is_silent():
    for data in (None, [], {"message": "API rate limit exceeded"}, {"tag_name": 5}):
        assert updater.check_for_update("0.1.2", http=FakeHttp(data)) is None


def test_updates_supported_only_frozen_or_env(monkeypatch):
    monkeypatch.delenv("ECOA_UPDATE_CHECK", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert updater.updates_supported() is False
    monkeypatch.setenv("ECOA_UPDATE_CHECK", "1")
    assert updater.updates_supported() is True
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("ECOA_UPDATE_CHECK", "0")
    assert updater.updates_supported() is False
    monkeypatch.delenv("ECOA_UPDATE_CHECK")
    assert updater.updates_supported() is True


# =========================================================================== download
def _info(**kw):
    info = updater.check_for_update("0.1.2", http=FakeHttp(release(**kw)))
    assert info is not None
    return info


def test_download_verifies_digest(tmp_path):
    seen = []
    path = updater.download_update(_info(), http=FakeHttp(), dest_dir=tmp_path, progress=seen.append)
    assert path == tmp_path / "Ecoa-Setup-0.9.0.exe" and path.read_bytes() == PAYLOAD
    assert seen and seen[-1] == 1.0
    assert not list(tmp_path.glob("*.part"))


def test_digest_mismatch_rejected(tmp_path):
    info = _info(digest="sha256:" + "0" * 64)
    with pytest.raises(updater.UpdateError):
        updater.download_update(info, http=FakeHttp(), dest_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []          # nothing left to run by accident


def test_size_mismatch_rejected_without_digest(tmp_path):
    info = _info(digest=None, size=len(PAYLOAD) + 1)
    with pytest.raises(updater.UpdateError):
        updater.download_update(info, http=FakeHttp(), dest_dir=tmp_path)
    info = _info(digest=None, size=len(PAYLOAD) - 1)
    with pytest.raises(updater.UpdateError):
        updater.download_update(info, http=FakeHttp(), dest_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_download_network_failure(tmp_path):
    with pytest.raises(updater.UpdateError):
        updater.download_update(_info(), http=FakeHttp(error=OSError("reset")), dest_dir=tmp_path)


def test_launch_refuses_unverified_file(tmp_path):
    info = _info()
    bad = tmp_path / info.asset_name
    bad.write_bytes(b"x" * len(PAYLOAD))           # right size, wrong content
    launched = []
    with pytest.raises(updater.UpdateError):
        updater.launch_installer(bad, info, popen=lambda *a, **k: launched.append(a))
    assert launched == []


def test_launch_uses_silent_update_flags(tmp_path):
    info = _info()
    path = updater.download_update(info, http=FakeHttp(), dest_dir=tmp_path)
    launched = []
    updater.launch_installer(path, info, popen=lambda cmd, **k: launched.append(cmd))
    cmd = launched[0]
    assert cmd[0] == str(path)
    for flag in ("/SILENT", "/SP-", "/NOCANCEL", "/CLOSEAPPLICATIONS", "/ECOAUPDATE"):
        assert flag in cmd
    assert ("/CURRENTUSER" in cmd) != ("/ALLUSERS" in cmd)


def test_installer_script_handles_update_flag():
    iss = (Path(__file__).resolve().parents[1] / "packaging" / "ecoa.iss").read_text(encoding="utf-8")
    assert "/ECOAUPDATE" in iss and "Check: IsEcoaUpdate" in iss


# =========================================================================== Qt
QtCore = pytest.importorskip("PyQt6.QtCore")
QtWidgets = pytest.importorskip("PyQt6.QtWidgets")


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def settings(tmp_path):
    return QtCore.QSettings(str(tmp_path / "ecoa-test.ini"), QtCore.QSettings.Format.IniFormat)


def test_notice_buttons_emit_signals(app):
    from ecoa.ui.updates import UpdateNotice

    host = QtWidgets.QWidget()
    lay = QtWidgets.QVBoxLayout(host)
    notice = UpdateNotice(host)
    lay.addWidget(notice)
    host.resize(420, 300)
    host.show()                                      # offscreen platform: nothing on the desktop
    try:
        assert not notice.isVisible()
        notice.show_available("0.9.0")
        app.processEvents()
        assert notice.isVisible() and "0.9.0" in notice.title.text()
        assert "disponível" in notice.title.text()
        hits = []
        notice.installRequested.connect(lambda: hits.append("install"))
        notice.notesRequested.connect(lambda: hits.append("notes"))
        notice.dismissed.connect(lambda: hits.append("later"))
        notice.skipRequested.connect(lambda: hits.append("skip"))
        notice.restartRequested.connect(lambda: hits.append("restart"))
        for b in (notice.btn_install, notice.btn_notes, notice.btn_later, notice.btn_skip):
            assert b.isVisible()
        assert not notice.btn_restart.isVisible()
        notice.btn_install.click()
        notice.btn_notes.click()
        notice.btn_later.click()
        assert not notice.isVisible()
        notice.show_available("0.9.0")
        notice.btn_skip.click()
        assert not notice.isVisible()
        notice.show_progress(0.5)
        app.processEvents()
        assert notice.bar.isVisible() and notice.bar.value() == 500
        notice.show_ready()
        app.processEvents()
        assert notice.btn_restart.isVisible() and not notice.btn_install.isVisible()
        notice.btn_restart.click()
        assert hits == ["install", "notes", "later", "skip", "restart"]
    finally:
        host.close()
        host.deleteLater()
        app.processEvents()


def test_controller_full_flow(app, settings, tmp_path, monkeypatch):
    from ecoa.ui.updates import UpdateController

    monkeypatch.setattr(updater, "download_dir", lambda: tmp_path / "dl")
    launched = []
    ctl = UpdateController(settings, http=FakeHttp(release()), current="0.1.2",
                           run_async=lambda fn: fn(), launcher=lambda cmd, **k: launched.append(cmd))
    events = []
    ctl.available.connect(lambda info: events.append(("available", info.version)))
    ctl.downloaded.connect(lambda p: events.append(("downloaded", Path(p).name)))
    ctl.failed.connect(lambda m: events.append(("failed", m)))
    assert ctl.auto_check is True                   # default on
    assert ctl.check(manual=False)
    app.processEvents()
    assert events == [("available", "0.9.0")]
    assert ctl.download()
    app.processEvents()
    assert events[-1] == ("downloaded", "Ecoa-Setup-0.9.0.exe")
    assert ctl.install() and launched and "/ECOAUPDATE" in launched[0]


def test_controller_skip_and_offline(app, settings):
    from ecoa.ui.updates import UpdateController

    ctl = UpdateController(settings, http=FakeHttp(release()), current="0.1.2", run_async=lambda fn: fn())
    ctl.skip("0.9.0")
    got = []
    ctl.available.connect(lambda info: got.append("available"))
    ctl.upToDate.connect(lambda manual: got.append(("up", manual)))
    ctl.checkFailed.connect(lambda msg, manual: got.append(("failed", manual)))
    ctl.check(manual=False)                         # skipped: silent
    ctl.check(manual=True)                          # manual ignores "Pular esta versão"
    ctl._http = FakeHttp(error=OSError("offline"))
    ctl.check(manual=False)                         # offline at startup: nothing shown
    ctl.check(manual=True)
    app.processEvents()
    assert got == [("up", False), "available", ("up", False), ("failed", True)]
    assert settings.value("updates/skipped_version") == "0.9.0"


def test_controller_digest_mismatch_reports_failure(app, settings, tmp_path, monkeypatch):
    from ecoa.ui.updates import UpdateController

    monkeypatch.setattr(updater, "download_dir", lambda: tmp_path / "dl")
    ctl = UpdateController(settings, http=FakeHttp(release(digest="sha256:" + "a" * 64)),
                           current="0.1.2", run_async=lambda fn: fn(), launcher=lambda *a, **k: None)
    failed = []
    ctl.failed.connect(failed.append)
    ctl.check()
    ctl.download()
    app.processEvents()
    assert failed and "integridade" in failed[0]
    assert ctl.install() is False


def test_docked_window_has_hidden_update_notice(app, settings):
    from ecoa.ui.windows import DockedWindow

    dock = DockedWindow(settings)
    try:
        dock.resize(420, 720)
        dock.show()
        app.processEvents()
        assert not dock.update_notice.isVisible()
        dock.update_notice.show_available("0.9.0")
        app.processEvents()
        assert dock.update_notice.isVisible()
    finally:
        dock.close()
        dock.deleteLater()
        app.processEvents()


def test_settings_dialog_update_controls(app):
    from ecoa.ui.settings_dialog import SettingsDialog

    class AboutOnly(SettingsDialog):
        """Only the "Sobre & atualizações" page: the full dialog would list microphones and
        read the credential store, which tests must not touch."""

        def _build(self, values):
            self.page = self._page_about(values)

    dlg = AboutOnly({"auto_update_check": False}, None, has_gpu=False)
    try:
        assert dlg.auto_update.isChecked() is False
        hits = []
        dlg.checkUpdatesRequested.connect(lambda: hits.append(True))
        dlg.btn_check_updates.click()
        assert hits == [True]
    finally:
        dlg.deleteLater()
        app.processEvents()


# =========================================================================== release list
def test_list_releases_parses_sorts_and_filters():
    data = [release("v0.1.2"), release("v0.1.10"), release("v0.2.0-rc1", prerelease=True),
            release("v0.1.3", draft=True), release("v0.1.5", url="https://evil.example/x.exe"),
            {"tag_name": "v0.1.1", "assets": []}, "junk"]
    http = FakeHttp(data)
    infos = updater.list_releases(http=http)
    assert [i.version for i in infos] == ["0.1.10", "0.1.2"]
    assert http.calls == [updater.LIST_URL]
    assert infos[0].sha256 == DIGEST and infos[0].asset_name == "Ecoa-Setup-0.1.10.exe"


def test_list_releases_errors_become_update_error():
    with pytest.raises(updater.UpdateError):
        updater.list_releases(http=FakeHttp(error=OSError("offline")))
    with pytest.raises(updater.UpdateError):
        updater.list_releases(http=FakeHttp({"message": "rate limited"}))


def test_about_page_builds_and_lists_versions(app, monkeypatch):
    from ecoa.ui import about_page
    from ecoa.ui.settings_dialog import SettingsDialog

    class AboutOnly(SettingsDialog):
        def _build(self, values):
            self.page = self._page_about(values)

    fake = FakeHttp([release("v0.1.2")])
    real = updater.list_releases
    monkeypatch.setattr(updater, "list_releases", lambda **_k: real(http=fake))
    assert about_page.open_url("https://evil.example/") is False
    opened = []
    monkeypatch.setattr(about_page, "open_url", lambda u: opened.append(u))
    dlg = AboutOnly({}, None, has_gpu=False)
    try:
        page = dlg.page
        assert set(page.sections) == {"Versão", "Feito por", "Atualizações",
                                      "Versões anteriores", "Contribuir", "Informações"}
        page.sections["Contribuir"].header.setChecked(True)
        assert page.sections["Contribuir"].content.isHidden() is False
        got = []
        dlg.installVersionRequested.connect(got.append)
        page._run = lambda fn: fn()
        page.load_versions()
        app.processEvents()
        assert page.versions_box.count() == 1
        row = page.versions_box.itemAt(0).widget()
        row.findChildren(QtWidgets.QPushButton)[-1].click()
        assert got and got[0].version == "0.1.2"
        page.btn_github.click()
        assert opened == [about_page.AUTHOR_URL]
    finally:
        dlg.deleteLater()
        app.processEvents()


def test_check_during_download_keeps_the_target(app, settings):
    from ecoa.ui.updates import UpdateController

    ctl = UpdateController(settings, http=FakeHttp(release()), current="0.1.2", run_async=lambda fn: fn())
    old = object()
    ctl.info, ctl.downloading = old, True          # an older release is downloading
    got = []
    ctl.available.connect(lambda info: got.append(info))
    ctl.check(manual=True)
    app.processEvents()
    assert ctl.info is old and got == []
