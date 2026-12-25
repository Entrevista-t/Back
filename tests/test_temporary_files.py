"""Recordings and report PDFs are working files: they are gone when the work is done, whatever its outcome."""
import importlib.util
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from test_delete_account import db  # noqa: F401  (fixture: a real SQLite database)
from test_security import ROOT, bearer, main  # noqa: F401

RESULT = {
    "transcript": "Bon dia", "llm_feedback": "Bé", "answer_quality_score": 0.72,
    "audio_metrics": {"duration_total": 60, "active_speech_time": 45, "confidence_index": 0.8,
                      "communication_rhythm_wpm": 145},
    "text_metrics": {"question_alignment": 0.6, "discourse_coherence": 0.7, "lexical_richness": 0.5,
                     "information_density": 0.4, "specificity_index": 0.3},
    "video_metrics": {"dominant_emotion": "neutral", "emotional_stability": 0.2},
}


def _load(name):
    spec = importlib.util.spec_from_file_location(f"real_{name}", ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def app(main, db, monkeypatch, tmp_path):  # noqa: F811
    """The real endpoint, background task, report and mail code; only the analysis, WeasyPrint and Resend are fakes."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    html = MagicMock()
    html.side_effect = lambda string, **_: MagicMock(
        write_pdf=lambda target: Path(target).write_bytes(b"%PDF " + string.encode()))
    monkeypatch.setitem(sys.modules, "weasyprint", MagicMock(HTML=html))
    resend = MagicMock()
    monkeypatch.setitem(sys.modules, "resend", resend)
    monkeypatch.setenv("RESEND_API_KEY", "test")
    pdf = _load("pdf_generator")
    seen = {}

    def generate(data):
        path = pdf.generar_pdf_entrevista(data)
        seen["data"], seen["pdf"] = data, Path(path).read_bytes()
        return path

    def analyze(video_path, question, language):
        seen["recording"] = Path(video_path).read_bytes()
        return RESULT

    monkeypatch.setattr(main, "generar_pdf_entrevista", generate)
    monkeypatch.setattr(main, "enviar_informe_per_correu", _load("email_service").enviar_informe_per_correu)
    monkeypatch.setattr(main, "analyze_interview", analyze)
    monkeypatch.setattr(main, "SessionLocal", sessionmaker(bind=db.get_bind()))
    db.add(main.Usuari(id=1, nom="Test", email="a@example.com", password="x"))
    db.add(main.Pregunta(id=1, text_pregunta="Q?"))
    db.commit()
    for old in main.INTERVIEW_UPLOAD_DIR.iterdir():  # `main` is shared by the tests of this module
        old.unlink()

    class App:
        client = TestClient(main.app, raise_server_exceptions=False)

        def upload(self, **fields):
            return self.client.post("/analyze", headers=bearer(main), data={"question": "Q?", **(fields or {"id_pregunta": "1"})},
                                    files={"video": ("a.webm", b"recording", "video/webm")})

        def files(self):
            return [p.name for d in (main.INTERVIEW_UPLOAD_DIR, tmp_path) for p in d.iterdir()]

        def interview(self):
            db.expire_all()
            return db.query(main.Entrevista).one()

    app = App()
    app.seen, app.resend, app.html = seen, resend, html
    return app


def test_the_report_and_the_mailed_pdf_are_complete(main, app):  # noqa: F811
    assert app.upload().status_code == 202
    assert app.seen["recording"] == b"recording"
    report = app.client.get("/entrevistas/1/informe", headers=bearer(main)).json()
    assert report == {"id_entrevista": 1, "estat_proces": "completat", "metriques": RESULT}
    data = {key: value for key, value in app.seen["data"].items() if key != "data"}
    assert data == {
        "nom_usuari": "Test", "pregunta": "Q?", "transcripcio": "Bon dia", "score": 72, "feedback_ia": "Bé",
        "qualitat": 72, "contingut": 60, "fluidesa": 87, "estructura": 70, "seguretat": 80, "lexic": 50,
        "emocional": 80, "alineacio_pregunta": 60, "coherencia_discurs": 70, "densitat_informativa": 40,
        "especificitat": 30, "wpm": 145, "wpm_percent": 90, "temps_parla": 75, "emocio_predominant": "Neutral",
    }
    mail = app.resend.Emails.send.call_args.args[0]
    assert mail["to"] == ["a@example.com"]
    assert [(a["filename"], bytes(a["content"])) for a in mail["attachments"]] == [
        ("Informe_Entrevista_Test.pdf", app.seen["pdf"])]


def test_nothing_is_left_after_a_successful_analysis(app):
    app.upload()
    assert app.files() == []
    assert (app.interview().estat_proces, app.interview().url_video) == ("completat", None)


@pytest.mark.parametrize("error", [RuntimeError("ffmpeg"), SystemExit(1)])
def test_nothing_is_left_when_the_analysis_stops_halfway(main, app, monkeypatch, error):  # noqa: F811
    monkeypatch.setattr(main, "analyze_interview", MagicMock(side_effect=error))
    try:
        app.upload()
    except BaseException as raised:  # SystemExit leaves the background task, as it would end the worker
        assert raised is error or error in getattr(raised, "exceptions", ()), raised
    assert app.files() == []
    if isinstance(error, Exception):
        assert (app.interview().estat_proces, app.interview().url_video) == ("error", None)


def test_nothing_is_left_when_the_pdf_or_the_mail_fails(main, app, monkeypatch):  # noqa: F811
    app.resend.Emails.send.side_effect = RuntimeError("mail")
    app.upload()
    assert app.files() == []
    monkeypatch.setattr(main, "enviar_informe_per_correu", MagicMock(side_effect=RuntimeError("template")))
    app.upload()
    assert app.files() == []
    app.html.side_effect = RuntimeError("render")
    app.upload()
    assert app.files() == []
    assert {e.estat_proces for e in main.SessionLocal().query(main.Entrevista)} == {"completat"}


def test_nothing_is_left_when_the_account_goes_during_the_analysis(main, app, monkeypatch):  # noqa: F811
    deleted = []  # an assert in here would be swallowed by the background task

    def analyze(*_):
        deleted.append(app.client.delete("/usuarios/1", headers=bearer(main)).status_code)
        return RESULT

    monkeypatch.setattr(main, "analyze_interview", analyze)
    app.upload()
    assert deleted == [200]
    assert app.files() == []
    app.resend.Emails.send.assert_not_called()


def test_nothing_is_left_when_the_interview_cannot_be_saved(main, app, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db, "commit", MagicMock(side_effect=RuntimeError("database")))
    assert app.upload().status_code == 500
    assert app.files() == []


def test_a_second_upload_keeps_its_own_recording(main, app, monkeypatch):  # noqa: F811
    first = "uploads/interviews/first.webm"
    Path(first).write_bytes(b"1")
    app.upload()
    entry = main.SessionLocal()
    entry.query(main.Entrevista).one().url_video = "/uploads/interviews/second.webm"
    entry.commit()
    Path("uploads/interviews/second.webm").write_bytes(b"2")
    main._process_interview_background(1, first, "Q?", "ca", "a@example.com", "Test")
    assert app.files() == ["second.webm"]
    assert app.interview().url_video == "/uploads/interviews/second.webm"


def test_a_file_that_cannot_be_deleted_changes_nothing_else(main, app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(main.Path, "unlink", MagicMock(side_effect=PermissionError))
    app.upload()
    assert app.interview().estat_proces == "completat"
    assert app.interview().url_video.startswith("/uploads/interviews/")  # deleting the account can still find it
    app.resend.Emails.send.assert_called_once()


def test_the_sample_reports_leave_no_pdf(main, app):  # noqa: F811
    assert app.client.get("/test-pdf", headers=bearer(main)).content.startswith(b"%PDF")
    assert app.client.post("/test-full-report", headers=bearer(main)).content.startswith(b"%PDF")
    assert len(app.resend.Emails.send.call_args.args[0]["attachments"]) == 1
    assert app.files() == []
