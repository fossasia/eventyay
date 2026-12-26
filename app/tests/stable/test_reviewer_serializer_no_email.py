from eventyay.api.serializers.review import ReviewerSerializer


def test_reviewer_serializer_omits_email():
    assert 'email' not in ReviewerSerializer.Meta.fields
    assert ReviewerSerializer.Meta.fields == ('code', 'fullname')
