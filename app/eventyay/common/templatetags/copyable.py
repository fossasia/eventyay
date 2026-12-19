from django import template
from django.utils.html import escape, format_html
from django.utils.translation import gettext_lazy as _


register = template.Library()


@register.filter
def copyable(value):
    escaped_value = escape(str(value))
    title = str(_('Copy'))
    return format_html(
        """
    <span data-destination="{value}"
            class="copyable-text"
            role="button"
            tabindex="0"
            data-toggle="tooltip"
            data-placement="top"
            title="{title}"
    >
        {value}
    </span>""",
        value=escaped_value,
        title=title,
    )
