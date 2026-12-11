from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import filters, viewsets

from eventyay.api.documentation import build_search_docs
from eventyay.api.mixins import PretalxViewSetMixin
from eventyay.api.serializers.mail import MailTemplateSerializer
from eventyay.base.models.mail import MailTemplate


class MailTemplateSearchFilter(filters.SearchFilter):
    # The schema documents the search term as ``q``; DRF reads ``search``
    # unless told otherwise, and no default filter backend is configured.
    search_param = "q"


@extend_schema_view(
    list=extend_schema(
        summary="List Mail Templates",
        parameters=[build_search_docs("role", "subject", "internal_name")],
    ),
    retrieve=extend_schema(summary="Show Mail Template"),
    create=extend_schema(summary="Create Mail Template"),
    update=extend_schema(summary="Update Mail Template"),
    partial_update=extend_schema(summary="Update Mail Template (Partial Update)"),
    destroy=extend_schema(summary="Delete Mail Template"),
)
class MailTemplateViewSet(PretalxViewSetMixin, viewsets.ModelViewSet):
    serializer_class = MailTemplateSerializer
    queryset = MailTemplate.objects.none()
    endpoint = "mail-templates"
    filter_backends = (MailTemplateSearchFilter,)
    search_fields = ("role", "subject", "internal_name")
    permission = "can_change_submissions"
    write_permission = "can_change_submissions"

    def get_queryset(self):
        return self.event.mail_templates.all().select_related("event").order_by("pk")
