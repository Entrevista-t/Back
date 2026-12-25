"""Account deletion against a real (SQLite) database, so the ORM relationships are exercised."""
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from test_security import bearer, main  # noqa: F401


@compiles(JSONB, "sqlite")
def _jsonb_as_json(type_, compiler, **kw):
    return "JSON"


@pytest.fixture
def db(main):  # noqa: F811
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    main.Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    main.app.dependency_overrides[main.get_db] = lambda: session
    yield session
    main.app.dependency_overrides.clear()
    session.close()


def _account(main, db, id, video, photo):  # noqa: F811
    (main.INTERVIEW_UPLOAD_DIR / video).write_bytes(b"v")
    (main.UPLOAD_DIR / photo).write_bytes(b"p")
    db.add(main.Usuari(id=id, nom="Test", email=f"{id}@example.com", password="x",
                       url_foto=f"/uploads/profile_pictures/{photo}"))
    db.flush()
    db.add(main.Entrevista(id_usuari=id, url_video=f"/uploads/interviews/{video}", estat_proces="completat",
                           metriques={"transcript": "t"}))
    db.commit()


def test_delete_removes_the_account_its_reports_and_its_files(main, db):  # noqa: F811
    _account(main, db, 1, "one.webm", "one.png")
    _account(main, db, 2, "two.webm", "two.png")
    client = TestClient(main.app)
    assert client.delete("/usuarios/2", headers=bearer(main)).status_code == 403
    response = client.delete("/usuarios/1", headers=bearer(main))
    assert response.status_code == 200
    assert [u.id for u in db.query(main.Usuari)] == [2]
    assert [e.id_usuari for e in db.query(main.Entrevista)] == [2]
    assert not (main.INTERVIEW_UPLOAD_DIR / "one.webm").exists() and not (main.UPLOAD_DIR / "one.png").exists()
    assert (main.INTERVIEW_UPLOAD_DIR / "two.webm").exists() and (main.UPLOAD_DIR / "two.png").exists()


def test_delete_never_touches_files_outside_the_upload_dirs(main, db):  # noqa: F811
    _account(main, db, 1, "one.webm", "one.png")
    outside = main.UPLOAD_DIR.parent / "keep.txt"
    outside.write_text("keep")
    db.query(main.Usuari).one().url_foto = "/uploads/keep.txt"
    db.query(main.Entrevista).one().url_video = "/uploads/interviews/../keep.txt"
    db.commit()
    assert TestClient(main.app).delete("/usuarios/1", headers=bearer(main)).status_code == 200
    assert outside.read_text() == "keep"


def test_delete_goes_on_when_a_file_cannot_be_removed(main, db, monkeypatch):  # noqa: F811
    _account(main, db, 1, "stuck.webm", "stuck.png")
    unlink, tried = main.Path.unlink, []

    def fail_first(self, *args, **kwargs):
        tried.append(self.name)
        if len(tried) == 1:
            raise PermissionError(self.name)
        unlink(self, *args, **kwargs)

    monkeypatch.setattr(main.Path, "unlink", fail_first)
    assert TestClient(main.app).delete("/usuarios/1", headers=bearer(main)).status_code == 200
    assert db.query(main.Usuari).count() == 0
    assert (main.UPLOAD_DIR / "stuck.png").exists() and not (main.INTERVIEW_UPLOAD_DIR / "stuck.webm").exists()


def test_delete_keeps_the_files_when_the_commit_fails(main, db, monkeypatch):  # noqa: F811
    _account(main, db, 1, "kept.webm", "kept.png")
    monkeypatch.setattr(db, "commit", MagicMock(side_effect=RuntimeError("database")))
    client = TestClient(main.app, raise_server_exceptions=False)
    assert client.delete("/usuarios/1", headers=bearer(main)).status_code == 500
    assert (main.INTERVIEW_UPLOAD_DIR / "kept.webm").exists() and (main.UPLOAD_DIR / "kept.png").exists()
