from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.benchmark_material_analysis import select_inputs


def test_select_inputs_accepts_fixture_stems_and_material_ids():
    inputs=[(Path("alpha.json"),SimpleNamespace(material_id="material-a")),
            (Path("beta.json"),SimpleNamespace(material_id="material-b"))]
    assert [path.stem for path,_ in select_inputs(inputs,["alpha","material-b"])]==["alpha","beta"]


def test_select_inputs_rejects_unknown_acceptance_cases():
    inputs=[(Path("alpha.json"),SimpleNamespace(material_id="material-a"))]
    with pytest.raises(ValueError,match="not found"):
        select_inputs(inputs,["missing-case"])
