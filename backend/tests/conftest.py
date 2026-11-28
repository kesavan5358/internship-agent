from itertools import count

import pytest
from sqlmodel import Session

from internship_agent.db import init_db, make_engine


@pytest.fixture
def engine(tmp_path):
    eng = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    init_db(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine):
    with Session(engine) as s:
        yield s


@pytest.fixture
def make_job(session):
    from internship_agent.dedup import add_job

    n = count()

    def _make(**overrides):
        i = next(n)
        fields = dict(
            company=f"Company {i}",
            title="Cybersecurity Intern",
            location="Dubai, UAE",
            apply_url=f"https://boards.greenhouse.io/c{i}/jobs/{i}",
            source="greenhouse",
            description="",
        )
        fields.update(overrides)
        job, created = add_job(session, **fields)
        assert created
        return job

    return _make
