from eventyay.api.serializers.order import AnswerSerializer


def test_handle_file_upload_keeps_existing_file():
    s = AnswerSerializer()
    payload = {'answer': 'file:keep'}
    assert s._handle_file_upload(payload) is payload
