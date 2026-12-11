"""TASK-5148 (epic 5142 W2, D6 D15): what the agent tells a person names the element, never its hidden key (J12, R5, S3)."""

from tests.helpers import reload_server


def test_hydrograph_names_peaks_sentence_reads_the_name_and_falls_back_to_the_key(env_vars):
    results = {
        "points": {
            "Outlet": {"kind": "outlet", "name": "Outlet", "peak": 30.0, "time_of_peak": "t"},
            "J12": {"kind": "junction", "name": "CH0+100-03A-J", "peak": 12.0, "time_of_peak": "t"},
            "J13": {"kind": "junction", "name": "", "peak": 5.0, "time_of_peak": "t"},
        }
    }
    h = reload_server().hydrographs
    text = h._say_results({}, {"results": results})
    assert (
        "CH0+100-03A</untrusted-data>" not in text
        and "CH0+100-03A-J</untrusted-data> 12.0" in text
        and "J12" not in text
        and "J13 5" in text
    )


def test_hydrograph_names_ensemble_critical_and_edge_sentences_read_the_name(env_vars):
    ens = {
        "design": {"J12": {"name": "CH0+100-03A-J"}},
        "critical": {"J12": {"duration_min": 60, "statistic": 12.0, "design_pattern": 3}},
        "edge_critical": [{"location": "J12", "duration_min": 60, "edge": "first", "durations_run": [60, 120]}],
    }
    h = reload_server().hydrographs
    text = h._say_results({}, {"results": {"ensemble": ens}})
    assert "CH0+100-03A-J 60 min" in text and "J12" not in text
