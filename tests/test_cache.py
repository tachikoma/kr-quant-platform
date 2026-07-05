import pandas as pd

from krquant.data.cache import ParquetCache


class RecordingSource:
    def __init__(self):
        self.index_calls = 0

    def index_ohlcv(self, *args, **kwargs):
        self.index_calls += 1
        return pd.DataFrame()


def test_get_index_fetch_missing_false_does_not_call_source(tmp_path):
    source = RecordingSource()
    cache = ParquetCache(root=tmp_path, source=source)

    result = cache.get_index("1028", "20240101", "20240131", fetch_missing=False)

    assert result.empty
    assert source.index_calls == 0
