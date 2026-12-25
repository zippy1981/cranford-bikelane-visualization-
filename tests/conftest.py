import os
import tempfile

# Importing app.server creates a feedback store; keep tests away from the real one.
os.environ["BIKEMAP_FEEDBACK_DIR"] = tempfile.mkdtemp(prefix="bikemap-test-")
os.environ.pop("BIKEMAP_SECRET", None)

import pandas as pd
import pytest

from app.feedback import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


@pytest.fixture
def private_survey() -> pd.DataFrame:
    """An invented 32-row survey with the counts from the brief and invented private columns."""

    def flags(n, start=0):
        on = {(start + i) % 32 for i in range(n)}
        return ["True" if i in on else "False" for i in range(32)]

    return pd.DataFrame(
        {
            "Timestamp": [f"2025-05-{i % 28 + 1:02d}" for i in range(32)],
            "Name": [f"Person{i} Example" for i in range(32)],
            "Email": [f"person{i}@example.com" for i in range(32)],
            "Phone": [f"555-010-{i:04d}" for i in range(32)],
            "Strava": [f"https://www.strava.com/athletes/{i}" for i in range(32)],
            "Is a minor": flags(2),
            "Home street": ["Springfield Ave"] * 32,
            "Comments about Springfield Ave": ["Please add a protected lane"] * 32,
            "Springfield Ave": flags(28),
            "Walnut Ave": flags(24, 3),
            "Centennial Ave": flags(23, 5),
            "Orange Ave": flags(23, 9),
            "Bloomingdale Ave": flags(18, 2),
            "South Ave": flags(3, 7),
            "Union Ave (unspecified north or south)": flags(1, 1),
            "N Union Ave": flags(2, 20),
            "S Union Ave": flags(1, 21),
            "Elizabeth Ave": flags(1, 22),
            "Lexington Ave": flags(1, 23),
            "Eastman St": flags(1, 24),
            "Rail trail": flags(2, 25),
            "Wants protected lanes": flags(18, 11),
            "Prefers non-major roads": flags(4, 12),
        }
    )
