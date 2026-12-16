from data_lifecycle_probe.engine.jsonpath import Selection, select


def test_jsonpath_selection() -> None:
    assert select({"items": [{"id": 3}]}, "items.0.id") == Selection(True, 3)
    assert select({"items": []}, "items.0").found is False
