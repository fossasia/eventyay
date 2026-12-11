import runpy
from pathlib import Path
from unittest.mock import Mock


def test_webhook_receiver_startup_does_not_print_hmac_secret(monkeypatch, capsys):
    server = Mock()
    monkeypatch.setattr('http.server.HTTPServer', Mock(return_value=server))
    script = Path(__file__).resolve().parents[3] / 'tools' / 'test_webhook_receiver.py'
    receiver = runpy.run_path(str(script))

    receiver['main']()

    output = capsys.readouterr().out
    assert 'Waiting for webhook deliveries' in output
    assert receiver['HMAC_SECRET'] not in output
    server.serve_forever.assert_called_once()
