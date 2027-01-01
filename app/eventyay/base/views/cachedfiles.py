from django.db.models import Q
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.functional import cached_property
from django.utils.timezone import now
from django.views.generic import TemplateView

from eventyay.base.models import CachedFile
from eventyay.helpers.http import ChunkBasedFileResponse
from eventyay.helpers.security import checkout_task_owner


class DownloadView(TemplateView):
    template_name = 'pretixbase/cachedfiles/pending.html'

    @cached_property
    def object(self) -> CachedFile:
        try:
            available = CachedFile.objects.filter(Q(expires__isnull=True) | Q(expires__gt=now()))
            o = get_object_or_404(available, id=self.kwargs['id'], web_download=True)
            if not o.is_allowed_for_session(
                checkout_task_owner(self.request),
                django_session_key=self.request.session.session_key,
            ):
                raise Http404()
            return o
        except ValueError:  # Invalid URLs
            raise Http404()

    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if 'ajax' in request.GET:
            return HttpResponse('1' if self.object.file else '0')
        elif self.object.file:
            resp = ChunkBasedFileResponse(self.object.file.file, content_type=self.object.type)
            resp['Content-Disposition'] = f'attachment; filename="{self.object.filename}"'
            return resp
        else:
            return super().get(request, *args, **kwargs)
