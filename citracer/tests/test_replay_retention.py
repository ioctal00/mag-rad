from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

import pytest

from scripts.run_readiness_panel import download_key_artifacts


class Client:
    def __init__(self, names, fail=False):
        self.names = names
        self.fail = fail

    def get_json(self, url):
        return {'artifacts': [{'path': n, 'size_bytes': 2} for n in self.names]}

    def request(self, url):
        if self.fail:
            raise HTTPError(url, 404, 'missing', {}, BytesIO())
        return b'{}'


def test_retains_assembly_inputs_not_duplicate_archives(tmp_path: Path):
    names = ['capture/nodes/distributed-capture.json',
             'capture/nodes/n/c/postgres-hook-events.json',
             'capture/nodes/n/c/postgres-metadata.json',
             'capture/nodes/n/c/postgres-activity.jsonl',
             'capture/nodes/n/c/auto-explain-a.json']
    download_key_artifacts(Client(names+['capture/nodes/n/c/archive.tar.gz']), 'run', tmp_path)
    assert all((tmp_path/n).read_bytes() == b'{}' for n in names)
    assert not (tmp_path/'capture/nodes/n/c/archive.tar.gz').exists()


def test_cannot_silently_drop_replay_source(tmp_path: Path):
    with pytest.raises(HTTPError):
        download_key_artifacts(Client(['source/collector-bundle.json'], fail=True), 'run', tmp_path)


def test_rejects_unsafe_replay_path(tmp_path: Path):
    with pytest.raises(ValueError, match='Unsafe'):
        download_key_artifacts(Client(['capture/nodes/../../../postgres-hook-events.json']), 'run', tmp_path)


def test_rejects_short_replay_download(tmp_path: Path):
    client = Client(['capture/nodes/distributed-capture.json'])
    client.request = lambda url: b''
    with pytest.raises(ValueError, match='Incomplete'):
        download_key_artifacts(client, 'run', tmp_path)
