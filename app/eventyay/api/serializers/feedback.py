from django.db.models import Q
from rest_framework import serializers

from eventyay.api.serializers.i18n import I18nAwareModelSerializer
from eventyay.api.versions import CURRENT_VERSIONS, register_serializer
from eventyay.base.models import Feedback, User
from eventyay.base.public_profile import is_anonymous, public_avatar_url, public_display_name


def _can_see_real_authors(context):
    if 'reveal_authors' not in context:
        request = context.get('request')
        context['reveal_authors'] = bool(
            request
            and getattr(request, 'event', None)
            and request.user.has_perm('base.orga_list_submission', request.event)
        )
    return context['reveal_authors']


def _serialize_author(author, context):
    if not author:
        return None
    return AuthorSerializer(author, context=context).data


class AuthorSerializer(serializers.ModelSerializer):
    code = serializers.SerializerMethodField()
    name = serializers.SerializerMethodField()
    avatar = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ('code', 'name', 'avatar')

    @property
    def _reveal(self):
        return _can_see_real_authors(self.context)

    def get_code(self, obj):
        if not self._reveal and is_anonymous(obj.profile):
            return None
        return obj.code

    def get_name(self, obj):
        return public_display_name(obj, reveal=self._reveal)

    def get_avatar(self, obj):
        request = self.context.get('request')
        return public_avatar_url(obj, getattr(request, 'event', None), reveal=self._reveal)


@register_serializer(versions=CURRENT_VERSIONS)
class FeedbackReplySerializer(I18nAwareModelSerializer):
    author = serializers.SerializerMethodField()

    class Meta:
        model = Feedback
        fields = (
            'id', 'talk', 'speaker', 'rating', 'review', 'author',
            'is_public', 'status', 'parent', 'created', 'updated'
        )
        read_only_fields = ('author', 'status', 'created', 'updated', 'is_public')

    def get_author(self, obj):
        if not obj.is_public:
            return None
        return _serialize_author(obj.author, self.context)


@register_serializer(versions=CURRENT_VERSIONS)
class FeedbackSerializer(I18nAwareModelSerializer):
    author = serializers.SerializerMethodField()
    replies = serializers.SerializerMethodField()

    class Meta:
        model = Feedback
        fields = (
            'id', 'talk', 'speaker', 'rating', 'review', 'author',
            'is_public', 'status', 'parent', 'created', 'updated', 'replies'
        )
        read_only_fields = ('author', 'status', 'created', 'updated')

    def get_author(self, obj):
        if not obj.is_public:
            return None
        return _serialize_author(obj.author, self.context)

    def get_replies(self, obj):
        """Return published replies visible to organisers or their target speakers."""
        if obj.parent_id is None:
            replies = obj.replies.filter(status='published').select_related('author').order_by('created')
            request = self.context.get('request')
            if not request or not _can_see_real_authors(self.context):
                if request and request.user.is_authenticated:
                    replies = replies.filter(
                        Q(is_public=True)
                        | (Q(talk__speakers=request.user) & (Q(speaker=request.user) | Q(speaker__isnull=True)))
                    ).distinct()
                else:
                    replies = replies.filter(is_public=True)
            return FeedbackReplySerializer(replies, many=True, context=self.context).data
        return []
