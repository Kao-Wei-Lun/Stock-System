import pytest
from flow_storage import check_storage


def test_capacity_stops_capture_without_deleting_evidence(tmp_path):
    folder=tmp_path/'flow_stream_events';folder.mkdir()
    path=folder/'evidence.json';path.write_text('1234567890')
    with pytest.raises(OSError,match='capacity'):
        check_storage(tmp_path,budget_bytes=5,minimum_free_bytes=0)
    assert path.read_text()=='1234567890'
