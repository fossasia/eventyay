from django.utils.translation import gettext_lazy as _

from eventyay.base.models import Order, OrderPosition
from eventyay.base.ticketoutput import BaseTicketOutput

from .utils import position_has_printable_badge


class BadgeOutputProvider(BaseTicketOutput):
    identifier = 'badge'
    verbose_name = _('Badge output')
    download_button_text = _('Download Badge')
    multi_download_enabled = True

    @property
    def is_enabled(self) -> bool:
        if 'eventyay.plugins.badges' not in self.event.plugins:
            return False
        return bool(self.settings.get('_enabled', default=False, as_type=bool))

    def is_available_for_order(self, order: Order) -> bool:
        if not self.is_enabled:
            return False
        return any(position_has_printable_badge(order.event, pos) for pos in order.positions_with_tickets)

    def is_available_for_position(self, position: OrderPosition) -> bool:
        if not self.is_enabled or not position.generate_ticket:
            return False
        return position_has_printable_badge(position.order.event, position)

    @property
    def preview_allowed(self) -> bool:
        return self.event.badge_layouts.filter(default=True).count() == 1

    def generate(self, op: OrderPosition, layout=None) -> tuple[str, str, bytes]:
        try:
            from .exporters import OPTIONS, render_pdf

            pdf_buffer = render_pdf(op.order.event, [op], OPTIONS['one'], layout_override=layout)
            if pdf_buffer is None:
                raise Exception('Failed to generate PDF')

            if hasattr(pdf_buffer, 'getvalue'):
                pdf_content = pdf_buffer.getvalue()
            else:
                pdf_content = pdf_buffer

            return 'badge.pdf', 'application/pdf', pdf_content

        except Exception as e:
            raise e

    def generate_order(self, order) -> tuple[str, str, bytes]:
        try:
            from .exporters import OPTIONS, render_pdf

            positions = list(
                order.positions.select_related('product', 'variation', 'addon_to', 'subevent', 'seat', 'voucher').prefetch_related(
                    'answers', 'answers__question', 'answers__options'
                )
            )

            # Filter positions that should generate tickets and have a printable badge layout
            valid_positions = [
                op for op in positions if op.generate_ticket and position_has_printable_badge(order.event, op)
            ]

            if not valid_positions:
                raise Exception('No badges to generate')

            pdf_buffer = render_pdf(
                order.event,
                valid_positions,
                OPTIONS['one'],
                raise_on_ambiguous_default=False,
            )
            if pdf_buffer is None:
                raise Exception('Failed to generate PDF')

            if hasattr(pdf_buffer, 'getvalue'):
                pdf_content = pdf_buffer.getvalue()
            else:
                pdf_content = pdf_buffer

            return f'badges_{order.code}.pdf', 'application/pdf', pdf_content

        except Exception as e:
            raise e

    @property
    def settings_form_fields(self):
        return super().settings_form_fields

    def settings_content_render(self, request):
        from django.template.loader import get_template

        template = get_template('pretixplugins/badges/form.html')
        return template.render({'request': request})
