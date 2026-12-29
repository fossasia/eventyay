import copy
import hashlib
import itertools
import json
import logging
import math
import os
import re
import subprocess
import tempfile
import uuid
from collections import OrderedDict
from functools import partial
from io import BytesIO

from arabic_reshaper import ArabicReshaper
from babel.numbers import get_currency_symbol
from bidi.algorithm import get_display
from django.conf import settings
from django.utils import translation
from django.contrib.staticfiles import finders
from django.dispatch import receiver
from django.utils.formats import date_format
from django.utils.html import conditional_escape
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from pypdf import PdfReader, PdfWriter
from zoneinfo import ZoneInfo
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib.colors import Color
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import getAscentDescent
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph

from eventyay.base.admission_validity import format_issued_admission_validity
from eventyay.base.i18n import language
from eventyay.base.invoice import ThumbnailingImageReader
from eventyay.base.models import Order, OrderPosition, Question
from eventyay.base.settings import PERSON_NAME_SCHEMES
from eventyay.base.signals import layout_image_variables, layout_text_variables
from eventyay.base.templatetags.money import money_filter
from eventyay.base.templatetags.phone_format import phone_format
from eventyay.presale.style import get_fonts

logger = logging.getLogger(__name__)

LAYOUT_TEXT_PLACEHOLDER_RE = re.compile(r'\{([^{}]+)\}')


def extract_layout_text_placeholders(text):
    if not text:
        return []
    return [match.group(1).strip() for match in LAYOUT_TEXT_PLACEHOLDER_RE.finditer(text)]


DEFAULT_VARIABLES = OrderedDict(
    (
        (
            'secret',
            {
                'label': _('Ticket code (barcode content)'),
                'editor_sample': 'tdmruoekvkpbv1o2mv8xccvqcikvr58u',
                'evaluate': lambda orderposition, order, event: (
                    orderposition.secret[:30] + '…' if len(orderposition.secret) > 32 else orderposition.secret
                ),
            },
        ),
        (
            'order',
            {
                'label': _('Order code'),
                'editor_sample': 'A1B2C',
                'evaluate': lambda orderposition, order, event: orderposition.order.code,
            },
        ),
        (
            'positionid',
            {
                'label': _('Order position number'),
                'editor_sample': '1',
                'evaluate': lambda orderposition, order, event: str(orderposition.positionid),
            },
        ),
        (
            'product',
            {
                'label': _('Product name'),
                'editor_sample': _('Sample product'),
                'evaluate': lambda orderposition, order, event: str(orderposition.product.name),
            },
        ),
        (
            'variation',
            {
                'label': _('Variation name'),
                'editor_sample': _('Sample variation'),
                'evaluate': lambda op, order, event: str(op.variation) if op.variation else '',
            },
        ),
        (
            'product_description',
            {
                'label': _('Product description'),
                'editor_sample': _('Sample product description'),
                'evaluate': lambda orderposition, order, event: str(orderposition.product.description),
            },
        ),
        (
            'productvar',
            {
                'label': _('Product name and variation'),
                'editor_sample': _('Sample product – sample variation'),
                'evaluate': lambda orderposition, order, event: (
                    f'{orderposition.product.name} - {orderposition.variation}'
                    if orderposition.variation
                    else str(orderposition.product.name)
                ),
            },
        ),
        (
            'productvar_description',
            {
                'label': _('Product variation description'),
                'editor_sample': _('Sample product variation description'),
                'evaluate': lambda orderposition, order, event: (
                    str(orderposition.variation.description)
                    if orderposition.variation
                    else str(orderposition.product.description)
                ),
            },
        ),
        (
            'product_category',
            {
                'label': _('Product category'),
                'editor_sample': _('Ticket category'),
                'evaluate': lambda orderposition, order, event: (
                    str(orderposition.product.category.name) if orderposition.product.category else ''
                ),
            },
        ),
        (
            'ticket_validity',
            {
                'label': _('Ticket validity'),
                'editor_sample': _('May 31st, 2025 – June 1st, 2025'),
                'evaluate': lambda orderposition, order, event: format_issued_admission_validity(
                    orderposition, event, fallback_to_event=True
                ),
            },
        ),
        (
            'price',
            {
                'label': _('Price'),
                'editor_sample': _('123.45 EUR'),
                'evaluate': lambda op, order, event: money_filter(op.price, event.currency),
            },
        ),
        (
            'price_with_addons',
            {
                'label': _('Price including add-ons'),
                'editor_sample': _('123.45 EUR'),
                'evaluate': lambda op, order, event: money_filter(
                    op.price + sum(p.price for p in op.addons.all() if not p.canceled),
                    event.currency,
                ),
            },
        ),
        (
            'attendee_name',
            {
                'label': _('Attendee name'),
                'editor_sample': _('John Doe'),
                'evaluate': lambda op, order, ev: (
                    op.attendee_name or (op.addon_to.attendee_name if op.addon_to else '')
                ),
            },
        ),
        (
            'attendee_job_title',
            {
                'label': _('Attendee job title'),
                'editor_sample': _('Sample job title'),
                'evaluate': lambda op, order, ev: op.job_title or (op.addon_to.job_title if op.addon_to else ''),
            },
        ),
        (
            'attendee_company',
            {
                'label': _('Attendee company'),
                'editor_sample': _('Sample company'),
                'evaluate': lambda op, order, ev: op.company or (op.addon_to.company if op.addon_to else ''),
            },
        ),
        (
            'attendee_address',
            {
                'label': _('Full attendee address'),
                'editor_sample': _('John Doe\nSample company\nSesame Street 42\n12345 Any City\nAtlantis'),
                'evaluate': lambda op, order, event: op.address_format(),
            },
        ),
        (
            'attendee_street',
            {
                'label': _('Attendee street'),
                'editor_sample': 'Sesame Street 42',
                'evaluate': lambda op, order, ev: op.street or (op.addon_to.street if op.addon_to else ''),
            },
        ),
        (
            'attendee_zipcode',
            {
                'label': _('Attendee ZIP code'),
                'editor_sample': '12345',
                'evaluate': lambda op, order, ev: op.zipcode or (op.addon_to.zipcode if op.addon_to else ''),
            },
        ),
        (
            'attendee_city',
            {
                'label': _('Attendee city'),
                'editor_sample': 'Any City',
                'evaluate': lambda op, order, ev: op.city or (op.addon_to.city if op.addon_to else ''),
            },
        ),
        (
            'attendee_state',
            {
                'label': _('Attendee state'),
                'editor_sample': 'Sample State',
                'evaluate': lambda op, order, ev: op.state or (op.addon_to.state if op.addon_to else ''),
            },
        ),
        (
            'attendee_country',
            {
                'label': _('Attendee country'),
                'editor_sample': 'Atlantis',
                'evaluate': lambda op, order, ev: (
                    str(getattr(op.country, 'name', ''))
                    or (str(getattr(op.addon_to.country, 'name', '')) if op.addon_to else '')
                ),
            },
        ),
        (
            'attendee_email',
            {
                'label': _('Attendee email'),
                'editor_sample': 'foo@bar.com',
                'evaluate': lambda op, order, ev: (
                    op.attendee_email or (op.addon_to.attendee_email if op.addon_to else '')
                ),
            },
        ),
        (
            'event_name',
            {
                'label': _('Event name'),
                'editor_sample': _('Sample event name'),
                'evaluate': lambda op, order, ev: str(ev.name),
            },
        ),
        (
            'event_series_name',
            {
                'label': _('Event series'),
                'editor_sample': _('Sample event name'),
                'evaluate': lambda op, order, ev: str(order.event.name),
            },
        ),
        (
            'event_date',
            {
                'label': _('Event date'),
                'editor_sample': _('May 31st, 2017'),
                'evaluate': lambda op, order, ev: ev.get_date_from_display(show_times=False),
            },
        ),
        (
            'event_date_range',
            {
                'label': _('Event date range'),
                'editor_sample': _('May 31st – June 4th, 2017'),
                'evaluate': lambda op, order, ev: ev.get_date_range_display(force_show_end=True),
            },
        ),
        (
            'event_begin',
            {
                'label': _('Event begin date and time'),
                'editor_sample': _('2017-05-31 20:00'),
                'evaluate': lambda op, order, ev: (
                    date_format(
                        ev.date_from.astimezone(ZoneInfo(ev.settings.timezone)),
                        'SHORT_DATETIME_FORMAT',
                    )
                    if ev.date_from
                    else ''
                ),
            },
        ),
        (
            'event_begin_date',
            {
                'label': _('Event begin date'),
                'editor_sample': _('2017-05-31'),
                'evaluate': lambda op, order, ev: (
                    date_format(
                        ev.date_from.astimezone(ZoneInfo(ev.settings.timezone)),
                        'SHORT_DATE_FORMAT',
                    )
                    if ev.date_from
                    else ''
                ),
            },
        ),
        (
            'event_begin_time',
            {
                'label': _('Event begin time'),
                'editor_sample': _('20:00'),
                'evaluate': lambda op, order, ev: ev.get_time_from_display(),
            },
        ),
        (
            'event_end',
            {
                'label': _('Event end date and time'),
                'editor_sample': _('2017-05-31 22:00'),
                'evaluate': lambda op, order, ev: (
                    date_format(
                        ev.date_to.astimezone(ZoneInfo(ev.settings.timezone)),
                        'SHORT_DATETIME_FORMAT',
                    )
                    if ev.date_to
                    else ''
                ),
            },
        ),
        (
            'event_end_date',
            {
                'label': _('Event end date'),
                'editor_sample': _('2017-05-31'),
                'evaluate': lambda op, order, ev: (
                    date_format(
                        ev.date_to.astimezone(ZoneInfo(ev.settings.timezone)),
                        'SHORT_DATE_FORMAT',
                    )
                    if ev.date_to
                    else ''
                ),
            },
        ),
        (
            'event_end_time',
            {
                'label': _('Event end time'),
                'editor_sample': _('22:00'),
                'evaluate': lambda op, order, ev: (
                    date_format(ev.date_to.astimezone(ZoneInfo(ev.settings.timezone)), 'TIME_FORMAT')
                    if ev.date_to
                    else ''
                ),
            },
        ),
        (
            'event_admission',
            {
                'label': _('Event admission date and time'),
                'editor_sample': _('2017-05-31 19:00'),
                'evaluate': lambda op, order, ev: (
                    date_format(
                        ev.date_admission.astimezone(ZoneInfo(ev.settings.timezone)),
                        'SHORT_DATETIME_FORMAT',
                    )
                    if ev.date_admission
                    else ''
                ),
            },
        ),
        (
            'event_admission_time',
            {
                'label': _('Event admission time'),
                'editor_sample': _('19:00'),
                'evaluate': lambda op, order, ev: (
                    date_format(
                        ev.date_admission.astimezone(ZoneInfo(ev.settings.timezone)),
                        'TIME_FORMAT',
                    )
                    if ev.date_admission
                    else ''
                ),
            },
        ),
        (
            'event_location',
            {
                'label': _('Event location'),
                'editor_sample': _('Random City'),
                'evaluate': lambda op, order, ev: str(ev.location),
            },
        ),
        (
            'telephone',
            {
                'label': _('Phone number'),
                'editor_sample': '+01 1234 567890',
                'evaluate': lambda op, order, ev: phone_format(order.phone),
            },
        ),
        (
            'email',
            {
                'label': _('Email'),
                'editor_sample': 'foo@bar.com',
                'evaluate': lambda op, order, ev: order.email,
            },
        ),
        (
            'invoice_name',
            {
                'label': _('Invoice address name'),
                'editor_sample': _('John Doe'),
                'evaluate': lambda op, order, ev: (
                    order.invoice_address.name if getattr(order, 'invoice_address', None) else ''
                ),
            },
        ),
        (
            'invoice_company',
            {
                'label': _('Invoice address company'),
                'editor_sample': _('Sample company'),
                'evaluate': lambda op, order, ev: (
                    order.invoice_address.company if getattr(order, 'invoice_address', None) else ''
                ),
            },
        ),
        (
            'invoice_street',
            {
                'label': _('Invoice address street'),
                'editor_sample': _('Sesame Street 42'),
                'evaluate': lambda op, order, ev: (
                    order.invoice_address.street if getattr(order, 'invoice_address', None) else ''
                ),
            },
        ),
        (
            'invoice_zipcode',
            {
                'label': _('Invoice address ZIP code'),
                'editor_sample': _('12345'),
                'evaluate': lambda op, order, ev: (
                    order.invoice_address.zipcode if getattr(order, 'invoice_address', None) else ''
                ),
            },
        ),
        (
            'invoice_city',
            {
                'label': _('Invoice address city'),
                'editor_sample': _('Sample city'),
                'evaluate': lambda op, order, ev: (
                    order.invoice_address.city if getattr(order, 'invoice_address', None) else ''
                ),
            },
        ),
        (
            'invoice_state',
            {
                'label': _('Invoice address state'),
                'editor_sample': _('Sample State'),
                'evaluate': lambda op, order, ev: (
                    order.invoice_address.state if getattr(order, 'invoice_address', None) else ''
                ),
            },
        ),
        (
            'invoice_country',
            {
                'label': _('Invoice address country'),
                'editor_sample': _('Atlantis'),
                'evaluate': lambda op, order, ev: (
                    str(getattr(order.invoice_address.country, 'name', ''))
                    if getattr(order, 'invoice_address', None)
                    else ''
                ),
            },
        ),
        (
            'addons',
            {
                'label': _('List of Add-Ons'),
                'editor_sample': _('Add-on 1\nAdd-on 2'),
                'evaluate': lambda op, order, ev: '\n'.join(
                    [
                        f'{p.product} - {p.variation}' if p.variation else str(p.product)
                        for p in (
                            op.addons.all()
                            if 'addons' in getattr(op, '_prefetched_objects_cache', {})
                            else op.addons.select_related('product', 'variation')
                        )
                        if not p.canceled
                    ]
                ),
            },
        ),
        (
            'organizer',
            {
                'label': _('Organizer name'),
                'editor_sample': _('Event organizer company'),
                'evaluate': lambda op, order, ev: str(order.event.organizer.name),
            },
        ),
        (
            'organizer_info_text',
            {
                'label': _('Organizer info text'),
                'editor_sample': _('Event organizer info text'),
                'evaluate': lambda op, order, ev: str(order.event.settings.organizer_info_text),
            },
        ),
        (
            'event_info_text',
            {
                'label': _('Event info text'),
                'editor_sample': _('Event info text'),
                'evaluate': lambda op, order, ev: str(order.event.settings.event_info_text),
            },
        ),
        (
            'now_date',
            {
                'label': _('Printing date'),
                'editor_sample': _('2017-05-31'),
                'evaluate': lambda op, order, ev: date_format(
                    now().astimezone(ZoneInfo(ev.settings.timezone)),
                    'SHORT_DATE_FORMAT',
                ),
            },
        ),
        (
            'now_datetime',
            {
                'label': _('Printing date and time'),
                'editor_sample': _('2017-05-31 19:00'),
                'evaluate': lambda op, order, ev: date_format(
                    now().astimezone(ZoneInfo(ev.settings.timezone)),
                    'SHORT_DATETIME_FORMAT',
                ),
            },
        ),
        (
            'now_time',
            {
                'label': _('Printing time'),
                'editor_sample': _('19:00'),
                'evaluate': lambda op, order, ev: (
                    date_format(now().astimezone(ZoneInfo(ev.settings.timezone)), 'TIME_FORMAT')
                    if ev.date_admission
                    else ''
                ),
            },
        ),
        (
            'seat',
            {
                'label': _('Seat: Full name'),
                'editor_sample': _('Ground floor, Row 3, Seat 4'),
                'evaluate': lambda op, order, ev: str(
                    op.seat if op.seat else _('General admission') if ev.seating_plan_id is not None else ''
                ),
            },
        ),
        (
            'seat_zone',
            {
                'label': _('Seat: zone'),
                'editor_sample': _('Ground floor'),
                'evaluate': lambda op, order, ev: str(
                    op.seat.zone_name if op.seat else _('General admission') if ev.seating_plan_id is not None else ''
                ),
            },
        ),
        (
            'seat_row',
            {
                'label': _('Seat: row'),
                'editor_sample': '3',
                'evaluate': lambda op, order, ev: str(op.seat.row_name if op.seat else ''),
            },
        ),
        (
            'seat_number',
            {
                'label': _('Seat: seat number'),
                'editor_sample': 4,
                'evaluate': lambda op, order, ev: str(op.seat.seat_number if op.seat else ''),
            },
        ),
    )
)
DEFAULT_IMAGES = OrderedDict([])


@receiver(layout_image_variables, dispatch_uid='pretix_base_layout_image_variables_questions')
def images_from_questions(sender, *args, **kwargs):
    # Question-image options are disabled for badges.
    # The imagearea element type is kept for future use (e.g. logos) but
    # file-type question answers are not offered in the editor dropdown.
    return {}


@receiver(layout_text_variables, dispatch_uid='pretix_base_layout_text_variables_questions')
def variables_from_questions(sender, *args, **kwargs):
    def get_answer(op, order, event, question_id):
        a = None
        if op.addon_to:
            if 'answers' in getattr(op.addon_to, '_prefetched_objects_cache', {}):
                try:
                    a = [a for a in op.addon_to.answers.all() if a.question_id == question_id][0]
                except IndexError:
                    pass
            else:
                a = op.addon_to.answers.filter(question_id=question_id).first()

        if 'answers' in getattr(op, '_prefetched_objects_cache', {}):
            try:
                a = [a for a in op.answers.all() if a.question_id == question_id][0]
            except IndexError:
                pass
        else:
            a = op.answers.filter(question_id=question_id).first()

        if not a:
            return ''
        else:
            return str(a)

    d = {}
    for q in sender.questions.all():
        if q.type == Question.TYPE_FILE:
            continue
        question_label = str(q.question)
        question_entry = {
            'label': _('Question: {question}').format(question=question_label),
            'editor_sample': question_label,
            'evaluate': partial(get_answer, question_id=q.pk),
            'question_label': question_label,
            'canonical_key': f'question_{q.pk}',
        }
        d[f'question_{q.pk}'] = question_entry
        if q.identifier:
            d[f'question_{q.identifier}'] = question_entry.copy()
    return d


def _get_attendee_name_part(key, op, order, ev):
    if isinstance(key, tuple):
        return ' '.join(p for p in [_get_attendee_name_part(c[0], op, order, ev) for c in key] if p)
    return op.attendee_name_parts.get(key, '')


def _get_ia_name_part(key, op, order, ev):
    return order.invoice_address.name_parts.get(key, '') if getattr(order, 'invoice_address', None) else ''


def get_images(event):
    v = copy.copy(DEFAULT_IMAGES)

    for recv, res in layout_image_variables.send(sender=event):
        v.update(res)

    return v


def get_variables(event):
    v = copy.copy(DEFAULT_VARIABLES)

    scheme = PERSON_NAME_SCHEMES[event.settings.name_scheme]
    for key, label, weight in scheme['fields']:
        v['attendee_name_%s' % key] = {
            'label': _('Attendee name: {part}').format(part=label),
            'editor_sample': scheme['sample'][key],
            'evaluate': partial(_get_attendee_name_part, key),
        }
    for i in range(2, len(scheme['fields']) + 1):
        for comb in itertools.combinations(scheme['fields'], i):
            v['attendee_name_%s' % ('_'.join(c[0] for c in comb))] = {
                'label': _('Attendee name: {part}').format(part=' + '.join(str(c[1]) for c in comb)),
                'editor_sample': ' '.join(str(scheme['sample'][c[0]]) for c in comb),
                'evaluate': partial(_get_attendee_name_part, comb),
            }

    v['invoice_name']['editor_sample'] = scheme['concatenation'](scheme['sample'])
    v['attendee_name']['editor_sample'] = scheme['concatenation'](scheme['sample'])

    for key, label, weight in scheme['fields']:
        v['invoice_name_%s' % key] = {
            'label': _('Invoice address name: {part}').format(part=label),
            'editor_sample': scheme['sample'][key],
            'evaluate': partial(_get_ia_name_part, key),
        }

    for recv, res in layout_text_variables.send(sender=event):
        v.update(res)

    return v


def font_supports_text(font_name, text):
    if font_name == 'AND':
        return False
    try:
        font_obj = pdfmetrics.getFont(font_name)
    except KeyError:
        return False
    face = getattr(font_obj, 'face', None)
    char_to_glyph = getattr(face, 'charToGlyph', None) if face is not None else None
    if char_to_glyph is None:
        return False
    for char in text:
        ch_ord = ord(char)
        if ch_ord < 32:
            continue
        glyph = char_to_glyph.get(ch_ord)
        if glyph is None or glyph == 0:
            return False
    return True


# Script detection patterns for font selection
_ARABIC_RE = re.compile(r'[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]')
_DEVANAGARI_RE = re.compile(r'[\u0900-\u097F]')
_CJK_RE = re.compile(
    r'[\u3000-\u303F\u3040-\u309F\u30A0-\u30FF\u31F0-\u31FF'
    r'\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]'
)
_HANGUL_RE = re.compile(r'[\uAC00-\uD7AF\u1100-\u11FF\u3130-\u318F]')
_THAI_RE = re.compile(r'[\u0E00-\u0E7F]')
_HEBREW_RE = re.compile(r'[\u0590-\u05FF\uFB1D-\uFB4F]')
_SCRIPT_RUNS_RE = re.compile(
    '|'.join(p.pattern for p in (_ARABIC_RE, _DEVANAGARI_RE, _CJK_RE, _HANGUL_RE, _THAI_RE, _HEBREW_RE))
)
_MARKUP_TAG_RE = re.compile(r'<[^>]*>')


def _detect_scripts(text):
    """Return a set of script identifiers present in *text*."""
    scripts = set()
    if _ARABIC_RE.search(text):
        scripts.add('arabic')
    if _DEVANAGARI_RE.search(text):
        scripts.add('devanagari')
    if _CJK_RE.search(text):
        scripts.add('cjk')
    if _HANGUL_RE.search(text):
        scripts.add('korean')
    if _THAI_RE.search(text):
        scripts.add('thai')
    if _HEBREW_RE.search(text):
        scripts.add('hebrew')
    return scripts


# Mapping of detected script to the font name registered in _register_fonts().
_SCRIPT_FONT_MAP = {
    'arabic': 'NotoNaskhArabic',
    'devanagari': 'NotoSansDevanagari',
    'cjk': 'NotoSansCJK',
    'korean': 'NotoSansKR',
    'thai': 'NotoSansThai',
    'hebrew': 'NotoSansHebrew',
}


def resolve_textarea_font(font, text_content):
    """
    Pick a font so ticket text can be drawn without glyph loss.

    Uses script-aware detection to select the right font for CJK, Thai,
    Hebrew, Arabic, Devanagari and other scripts before falling back.
    """
    if not text_content:
        return font, text_content

    if font != 'AND' and font_supports_text(font, text_content):
        return font, text_content

    # Try a script-specific font if text is single-script.
    scripts = _detect_scripts(text_content)
    if len(scripts) == 1:
        script_key = next(iter(scripts))
        candidate = _SCRIPT_FONT_MAP.get(script_key)
        if candidate:
            target = candidate + ' B' if ' B' in font else candidate
            if font_supports_text(target, text_content):
                return target, text_content
            if font_supports_text(candidate, text_content):
                return candidate, text_content

    for script_key in scripts:
        candidate = _SCRIPT_FONT_MAP.get(script_key)
        if candidate:
            target = candidate + ' B' if ' B' in font else candidate
            if font_supports_text(target, text_content):
                return target, text_content
            if font_supports_text(candidate, text_content):
                return candidate, text_content

    base_text = _SCRIPT_RUNS_RE.sub('', text_content)
    if base_text.strip() and not font_supports_text(font, base_text):
        suffix = next((s for s in (' B I', ' B', ' I') if font.endswith(s)), '')
        fallback = 'Open Sans' + suffix
        chars = set(base_text)
        in_font = {c for c in chars if font_supports_text(font, c)}
        in_fallback = {c for c in chars if font_supports_text(fallback, c)}
        if in_fallback - in_font:
            return fallback, text_content
    return font, text_content


def cover_missing_glyphs(text, base_font, cover_font):
    """Wrap runs that *base_font* cannot draw and *cover_font* can.

    Call this after HTML escaping and script-font tags are in place. It keeps
    Latin text on Open Sans when a CJK font was selected, while fullwidth
    punctuation that only the selected font contains stays in that font.
    """
    if not text or not cover_font or cover_font == base_font:
        return text
    if any(char in cover_font for char in '<>"&'):
        return text

    def wrap_plain(plain):
        parts = []
        run = []
        use_cover = None

        def flush():
            nonlocal run, use_cover
            if not run:
                return
            chunk = ''.join(run)
            if use_cover:
                parts.append(f'<font name="{cover_font}">{chunk}</font>')
            else:
                parts.append(chunk)
            run = []

        for char in plain:
            needs_cover = (
                ord(char) >= 32
                and not font_supports_text(base_font, char)
                and font_supports_text(cover_font, char)
            )
            if run and needs_cover != use_cover:
                flush()
            run.append(char)
            use_cover = needs_cover
        flush()
        return ''.join(parts)

    pieces = []
    cursor = 0
    for match in _MARKUP_TAG_RE.finditer(text):
        pieces.append(wrap_plain(text[cursor:match.start()]))
        pieces.append(match.group(0))
        cursor = match.end()
    pieces.append(wrap_plain(text[cursor:]))
    return ''.join(pieces)


FLOW_DIRECTIONS = ('down', 'up', 'left', 'right')
FLOW_STYLE_KEYS = (
    'fontsize',
    'fontfamily',
    'bold',
    'italic',
    'align',
    'color',
    'width',
    'downward',
    'autofit_width',
    'height',
)


def _flow_float(value, default=0.0):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def _flow_direction(members):
    for member in members:
        direction = member.get('flow_direction') or 'down'
        if direction in FLOW_DIRECTIONS:
            return direction
    return 'down'


def _flow_sort_key(obj, direction):
    left = _flow_float(obj.get('left'))
    bottom = _flow_float(obj.get('bottom'))
    if direction == 'down':
        return (-bottom, left)
    if direction == 'up':
        return (bottom, left)
    if direction == 'left':
        return (left, -bottom)
    return (-left, -bottom)


def _flow_adopt_slot_style(members):
    return all(bool(member.get('flow_adopt_slot_style', True)) for member in members)


def _copy_slot_style(drawn, slot):
    for key in FLOW_STYLE_KEYS:
        if key in slot:
            drawn[key] = copy.deepcopy(slot[key])


IMPLICIT_LEFT_TOLERANCE_MM = 8.0
IMPLICIT_MAX_GAP_MM = 20.0
IMPLICIT_GAP_FONT_FACTOR = 3.5


def _textarea_extent_mm(obj):
    height = obj.get('height')
    if height not in (None, ''):
        return _flow_float(height)
    return _flow_float(obj.get('fontsize'), 10.0) * 25.4 / 72


def _cluster_textarea_indices_by_left(indices, copies):
    items = sorted(indices, key=lambda index: _flow_float(copies[index].get('left')))
    clusters = []
    current = []
    anchor = None
    for index in items:
        left = _flow_float(copies[index].get('left'))
        if anchor is None or abs(left - anchor) <= IMPLICIT_LEFT_TOLERANCE_MM:
            if anchor is None:
                anchor = left
            current.append(index)
        else:
            clusters.append(current)
            current = [index]
            anchor = left
    if current:
        clusters.append(current)
    return clusters


def _valid_flow_group(value):
    return value if isinstance(value, str) and value else None


def _horizontal_spans_overlap(obj_a, obj_b):
    width_a = _flow_float(obj_a.get('width'))
    width_b = _flow_float(obj_b.get('width'))
    if width_a <= 0 or width_b <= 0:
        return True
    left_a = _flow_float(obj_a.get('left'))
    left_b = _flow_float(obj_b.get('left'))
    return left_a < left_b + width_b and left_b < left_a + width_a


def _split_vertical_stacks(indices, copies):
    if not indices:
        return []
    ordered = sorted(indices, key=lambda index: -_flow_float(copies[index].get('bottom')))
    stacks = []
    current = [ordered[0]]
    for previous, index in zip(ordered, ordered[1:]):
        gap = _flow_float(copies[previous].get('bottom')) - _flow_float(copies[index].get('bottom'))
        extent = max(_textarea_extent_mm(copies[previous]), _textarea_extent_mm(copies[index]))
        limit = min(IMPLICIT_MAX_GAP_MM, max(12.0, extent * IMPLICIT_GAP_FONT_FACTOR))
        if 0 < gap <= limit and _horizontal_spans_overlap(copies[previous], copies[index]):
            current.append(index)
        else:
            stacks.append(current)
            current = [index]
    stacks.append(current)
    return stacks


def assign_implicit_flow_groups(layout):
    """Group stacked textareas so empty/hidden fields close their gaps.

    Explicit ``flow_group`` values are left unchanged. Implicit groups pack
    position only and do not adopt another field's style.
    """
    copies = [copy.deepcopy(obj) for obj in layout or []]
    existing_groups = {
        group_id
        for obj in copies
        if (group_id := _valid_flow_group(obj.get('flow_group'))) is not None
    }
    candidates = [
        index
        for index, obj in enumerate(copies)
        if obj.get('type') == 'textarea'
        and not _valid_flow_group(obj.get('flow_group'))
        and not obj.get('flow_lock')
    ]
    group_number = 0
    for column in _cluster_textarea_indices_by_left(candidates, copies):
        for stack in _split_vertical_stacks(column, copies):
            if len(stack) < 2:
                continue
            group_number += 1
            group_id = f'implicit-stack-{group_number}'
            while group_id in existing_groups:
                group_number += 1
                group_id = f'implicit-stack-{group_number}'
            existing_groups.add(group_id)
            for index in stack:
                copies[index]['flow_group'] = group_id
                copies[index]['flow_direction'] = copies[index].get('flow_direction') or 'down'
                copies[index]['flow_adopt_slot_style'] = False
    return copies


def drop_line_emptied_by_placeholder(original_line, resolved_line, emptied_placeholder):
    if not emptied_placeholder or str(resolved_line).strip():
        return False
    return '{' in (original_line or '')


def _flow_textarea_vertical_span(obj, bottom=None):
    bottom = _flow_float(bottom if bottom is not None else obj.get('bottom'))
    extent = _textarea_extent_mm(obj)
    if obj.get('downward', False):
        return bottom - extent, bottom
    return bottom, bottom + extent


def _flow_textarea_stack_span(obj, bottom):
    bottom = _flow_float(bottom)
    extent = _textarea_extent_mm(obj)
    return bottom - extent, bottom


def _flow_textarea_collision_span(obj, bottom):
    stack_low, stack_high = _flow_textarea_stack_span(obj, bottom)
    render_low, render_high = _flow_textarea_vertical_span(obj, bottom)
    return min(stack_low, render_low), max(stack_high, render_high)


def _flow_member_vertical_span(obj):
    bottom = _flow_float(obj.get('bottom'))
    if obj.get('type') == 'textarea':
        return _flow_textarea_vertical_span(obj, bottom)
    size = _flow_float(obj.get('size', obj.get('height', obj.get('width', 0))))
    return bottom, bottom + size


def _vertical_spans_overlap(span_a, span_b):
    return span_a[0] < span_b[1] and span_b[0] < span_a[1]


def _downward_slot_gaps(slots):
    textarea_slots = [slot for slot in slots if slot.get('type') == 'textarea']
    gaps = []
    for prev_slot, cur_slot in zip(textarea_slots, textarea_slots[1:]):
        prev_low, _ = _flow_textarea_vertical_span(prev_slot)
        _, cur_high = _flow_textarea_vertical_span(cur_slot)
        gaps.append(max(0.0, prev_low - cur_high))
    return gaps


def _tighten_downward_flow_spacing(
    packed,
    locked_members=None,
    slot_gaps=None,
    obstacles=None,
    page_size_mm=None,
):
    """Place each downward-flow textarea below the previous textarea using designed slot gaps."""
    locked_members = locked_members or []
    slot_gaps = slot_gaps or []
    obstacles = obstacles or []
    textareas = [item for item in packed if item.get('type') == 'textarea']
    if len(textareas) < 2:
        return [copy.deepcopy(item) for item in packed]

    adjusted = []
    last_text = None
    text_index = 0
    for item in packed:
        drawn = copy.deepcopy(item)
        if drawn.get('type') != 'textarea':
            adjusted.append(drawn)
            continue
        slot_bottom = _flow_float(drawn.get('bottom'))
        if last_text is None:
            adjusted.append(drawn)
            last_text = drawn
            text_index += 1
            continue
        last_low, _ = _flow_textarea_vertical_span(last_text)
        gap = slot_gaps[text_index - 1] if text_index - 1 < len(slot_gaps) else 0.0
        desired_top = last_low - gap
        if drawn.get('downward', False):
            target_bottom = desired_top
        else:
            target_bottom = desired_top - _textarea_extent_mm(drawn)
        new_span = _flow_textarea_collision_span(drawn, target_bottom)
        blocked = False
        for lock in locked_members:
            if _vertical_spans_overlap(new_span, _flow_member_vertical_span(lock)):
                blocked = True
                break
        if not blocked:
            probe = copy.deepcopy(drawn)
            probe['bottom'] = str(target_bottom)
            if not _fits_within_page(probe, page_size_mm) or _overlaps_any(
                probe, obstacles + adjusted
            ):
                blocked = True
        if blocked:
            target_bottom = slot_bottom
        drawn['bottom'] = str(target_bottom)
        adjusted.append(drawn)
        last_text = drawn
        text_index += 1
    return adjusted


def _flow_object_bounds(obj):
    left = _flow_float(obj.get('left'))
    bottom = _flow_float(obj.get('bottom'))
    obj_type = obj.get('type')
    if obj_type == 'textarea':
        low, high = _flow_textarea_vertical_span(obj, bottom)
        width = max(0.0, _flow_float(obj.get('width')))
        return left, left + width, low, high
    if obj_type == 'imagearea':
        width = max(0.0, _flow_float(obj.get('width')))
        height = max(0.0, _flow_float(obj.get('height')))
        return left, left + width, bottom, bottom + height
    size = max(0.0, _flow_float(obj.get('size', obj.get('height', obj.get('width', 0)))))
    return left, left + size, bottom, bottom + size


def _fits_within_page(obj, page_size_mm):
    if page_size_mm is None:
        return True
    page_w, page_h = page_size_mm
    x0, x1, y0, y1 = _flow_object_bounds(obj)
    return x0 >= -0.01 and y0 >= -0.01 and x1 <= page_w + 0.01 and y1 <= page_h + 0.01


def _bounds_overlap(obj_a, obj_b):
    ax0, ax1, ay0, ay1 = _flow_object_bounds(obj_a)
    bx0, bx1, by0, by1 = _flow_object_bounds(obj_b)
    return ax0 < bx1 and bx0 < ax1 and ay0 < by1 and by0 < ay1


def _overlaps_any(obj, others):
    return any(_bounds_overlap(obj, other) for other in others)


def _flow_fixed_obstacles(copies, group_indices, is_empty):
    """Return objects that stay put while this flow group is packed."""
    group_index_set = set(group_indices)
    obstacles = []
    for index, obj in enumerate(copies):
        if index in group_index_set:
            continue
        if obj.get('type') == 'textarea' and is_empty(obj):
            continue
        obstacles.append(obj)
    return obstacles


def _overlaps_locked_members(obj, locked_members):
    if not locked_members:
        return False
    span = _flow_member_vertical_span(obj)
    return any(_vertical_spans_overlap(span, _flow_member_vertical_span(lock)) for lock in locked_members)


def _split_segments_by_locked_text(ordered_indices, copies, is_empty):
    segments = []
    current = []
    for index in ordered_indices:
        obj = copies[index]
        if obj.get('flow_lock'):
            if obj.get('type') == 'textarea' and not is_empty(obj):
                if current:
                    segments.append(current)
                    current = []
            continue
        current.append(index)
    if current:
        segments.append(current)
    return segments


def apply_layout_flow(layout, is_empty, implicit_groups=False, page_size_mm=None):
    """Pack flow-group members into remaining designed slots.

    Unlocked empty/hidden members are skipped. Remaining visible members map onto
    designed slots in flow order (1st visible → 1st slot). When
    ``flow_adopt_slot_style`` is enabled, the moving field copies the destination
    slot's typography and width. Stacked badge textareas without a group are packed
    when ``implicit_groups`` is enabled.
    """
    if implicit_groups:
        copies = assign_implicit_flow_groups(layout)
    else:
        copies = [copy.deepcopy(obj) for obj in layout or []]
    groups = OrderedDict()
    for index, obj in enumerate(copies):
        group_id = _valid_flow_group(obj.get('flow_group'))
        if group_id:
            groups.setdefault(group_id, []).append(index)

    if not groups:
        return copies

    replacements = {}
    skip_indices = set()

    for indices in groups.values():
        members = [copies[i] for i in indices]
        direction = _flow_direction(members)
        adopt = _flow_adopt_slot_style(members)
        ordered_indices = sorted(indices, key=lambda index: _flow_sort_key(copies[index], direction))
        locked_members = [copies[index] for index in indices if copies[index].get('flow_lock')]
        obstacles = _flow_fixed_obstacles(copies, indices, is_empty)
        segments = _split_segments_by_locked_text(ordered_indices, copies, is_empty)

        for seg_indices in segments:
            unlocked = [copies[index] for index in seg_indices]
            visible_pairs = [
                (slot_pos, copies[index])
                for slot_pos, index in enumerate(seg_indices)
                if not is_empty(copies[index])
            ]
            skipped_slots = len(visible_pairs) < len(seg_indices)
            packed = []
            placed_slot_indices = []
            slot_cursor = 0

            for orig_pos, vis in visible_pairs:
                chosen_pos = None
                chosen_drawn = None
                for candidate_pos in range(slot_cursor, orig_pos + 1):
                    slot = copies[seg_indices[candidate_pos]]
                    candidate = copy.deepcopy(vis)
                    candidate['left'] = slot.get('left', candidate.get('left'))
                    candidate['bottom'] = slot.get('bottom', candidate.get('bottom'))
                    if adopt:
                        _copy_slot_style(candidate, slot)
                    if not _fits_within_page(candidate, page_size_mm):
                        continue
                    if _overlaps_locked_members(candidate, locked_members):
                        continue
                    if _overlaps_any(candidate, obstacles + packed):
                        continue
                    chosen_pos = candidate_pos
                    chosen_drawn = candidate
                    break

                if chosen_drawn is None:
                    chosen_pos = orig_pos
                    chosen_drawn = copy.deepcopy(vis)

                packed.append(chosen_drawn)
                placed_slot_indices.append(seg_indices[chosen_pos])
                slot_cursor = chosen_pos + 1

            if direction == 'down' and skipped_slots:
                slot_gaps = _downward_slot_gaps(unlocked)
                packed = _tighten_downward_flow_spacing(
                    packed,
                    locked_members,
                    slot_gaps,
                    obstacles=obstacles,
                    page_size_mm=page_size_mm,
                )

            for slot_idx in seg_indices:
                skip_indices.add(slot_idx)
            for drawn, slot_idx in zip(packed, placed_slot_indices):
                replacements.setdefault(slot_idx, []).append(drawn)

    result = []
    for index, obj in enumerate(copies):
        if index in replacements:
            result.extend(replacements[index])
        if index in skip_indices:
            continue
        result.append(obj)
    return result


class Renderer:
    implicit_flow_groups = False
    drop_emptied_placeholder_lines = False

    def __init__(self, event, layout, background_file):
        self.layout = layout
        self.background_file = background_file
        self.variables = get_variables(event)
        self.images = get_images(event)
        self.event = event
        if self.background_file:
            self.bg_bytes = self.background_file.read()
            try:
                self.background_file.close()
            except OSError:
                pass
            self.background_file = None
            # pypdf 7 only allows content changes on pages that belong to a writer.
            reader = PdfReader(BytesIO(self.bg_bytes), strict=False)
            self.bg_pdf = PdfWriter()
            self.bg_pdf.add_page(reader.pages[0])
            correct_page_media_box(self.bg_pdf.pages[0])
        else:
            self.bg_bytes = None
            self.bg_pdf = None

    @classmethod
    def _register_fonts(cls):
        pdfmetrics.registerFont(TTFont('Open Sans', finders.find('fonts/OpenSans-Regular.ttf')))
        pdfmetrics.registerFont(TTFont('Open Sans I', finders.find('fonts/OpenSans-Italic.ttf')))
        pdfmetrics.registerFont(TTFont('Open Sans B', finders.find('fonts/OpenSans-Bold.ttf')))
        pdfmetrics.registerFont(TTFont('Open Sans B I', finders.find('fonts/OpenSans-BoldItalic.ttf')))
        try:
            and_font = finders.find('fonts/AND-Regular.ttf')
            if and_font:
                pdfmetrics.registerFont(TTFont('AND', and_font))
        except (OSError, TypeError, ValueError) as exc:
            logger.warning('Failed to register AND font: %s', exc)

        try:
            pdfmetrics.registerFont(TTFont('NotoNaskhArabic', finders.find('fonts/NotoNaskhArabic-Regular.ttf')))
            pdfmetrics.registerFont(TTFont('NotoNaskhArabic B', finders.find('fonts/NotoNaskhArabic-Bold.ttf')))
            pdfmetrics.registerFont(TTFont('NotoSansDevanagari', finders.find('fonts/NotoSansDevanagari-Regular.ttf')))
            pdfmetrics.registerFont(TTFont('NotoSansDevanagari B', finders.find('fonts/NotoSansDevanagari-Bold.ttf')))
        except (FileNotFoundError, OSError) as exc:
            logger.warning("Failed to register fallback fonts: %s", exc)

        # Optional multilingual fonts (CJK, Korean, Thai, Hebrew)
        multilingual_fonts = [
            ('NotoSansCJK', 'fonts/NotoSansSC-Regular.ttf', 'CJK'),
            ('NotoSansKR', 'fonts/NotoSansKR-Regular.ttf', 'Korean'),
            ('NotoSansThai', 'fonts/NotoSansThai-Regular.ttf', 'Thai'),
            ('NotoSansHebrew', 'fonts/NotoSansHebrew-Regular.ttf', 'Hebrew'),
        ]
        for font_name, font_path, label in multilingual_fonts:
            try:
                font_file = finders.find(font_path)
                if font_file:
                    pdfmetrics.registerFont(TTFont(font_name, font_file))
            except (FileNotFoundError, OSError, TypeError, ValueError) as exc:
                logger.warning('Failed to register %s font: %s', label, exc)



        for family, styles in get_fonts().items():
            pdfmetrics.registerFont(TTFont(family, finders.find(styles['regular']['truetype'])))
            if 'italic' in styles:
                pdfmetrics.registerFont(TTFont(family + ' I', finders.find(styles['italic']['truetype'])))
            if 'bold' in styles:
                pdfmetrics.registerFont(TTFont(family + ' B', finders.find(styles['bold']['truetype'])))
            if 'bolditalic' in styles:
                pdfmetrics.registerFont(TTFont(family + ' B I', finders.find(styles['bolditalic']['truetype'])))

    def _draw_poweredby(self, canvas: Canvas, op: OrderPosition, o: dict):
        content = o.get('content', 'dark')
        if content not in ('dark', 'white'):
            content = 'dark'

        cache_key = f'poweredby_{content}_{o.get("size")}'
        if not hasattr(self, '_image_cache'):
            self._image_cache = {}

        if cache_key in self._image_cache:
            ir, width, height = self._image_cache[cache_key]
        else:
            img = finders.find(f'pretixpresale/pdf/powered_by_eventyay_{content}.png')
            ir = ThumbnailingImageReader(img)
            try:
                width, height = ir.resize(None, float(o['size']) * mm, 300)
            except Exception:
                logger.exception('Can not resize image')
                width, height = float(o['size']) * mm, float(o['size']) * mm
            self._image_cache[cache_key] = (ir, width, height)

        canvas.drawImage(
            ir,
            float(o['left']) * mm,
            float(o['bottom']) * mm,
            width=width,
            height=height,
            preserveAspectRatio=True,
            anchor='n',
            mask='auto',
        )

    def _draw_barcodearea(self, canvas: Canvas, op: OrderPosition, o: dict):
        content = o.get('content', 'secret')
        content_dict = {
            'event': str(op.event),
            'ticket': op.secret,
            'lead': op.pseudonymization_id,
        }
        content = json.dumps(content_dict)
        level = 'H'
        if len(content) > 32:
            level = 'M'
        if len(content) > 128:
            level = 'L'
        reqs = float(o['size']) * mm
        qrw = QrCodeWidget(content, barLevel=level, barHeight=reqs, barWidth=reqs)
        d = Drawing(reqs, reqs)
        d.add(qrw)
        qr_x = float(o['left']) * mm
        qr_y = float(o['bottom']) * mm
        renderPDF.draw(d, canvas, qr_x, qr_y)

    def _get_ev(self, op, order):
        return op.subevent or order.event

    def _get_layout_hidden_fields(self, op: OrderPosition):
        return set()

    def _resolve_question_label_to_variable_key(self, label):
        normalized = label.strip().lower()
        if not normalized:
            return None

        for var_key, var in self.variables.items():
            question_label = var.get('question_label')
            if question_label and question_label.strip().lower() == normalized:
                return var_key
        return None

    def _resolve_layout_variable_key(self, key):
        key = key.strip()
        if key == 'item':
            return 'event_name'
        if key.lower().startswith('question:'):
            return self._resolve_question_label_to_variable_key(key.split(':', 1)[1])
        return key

    def _canonical_layout_variable_key(self, key):
        resolved = self._resolve_layout_variable_key(key)
        if not resolved:
            return key.strip()

        var = self.variables.get(resolved, {})
        return var.get('canonical_key', resolved)

    def _evaluate_layout_variable(self, key, op: OrderPosition, order: Order, ev):
        key = self._resolve_layout_variable_key(key) or key.strip()
        if key == 'item':
            key = 'event_name'
        if key.startswith('productmeta:') or key.startswith('itemmeta:'):
            prefix_len = 12 if key.startswith('productmeta:') else 9
            return op.product.meta_data.get(key[prefix_len:]) or ''
        if key.startswith('meta:'):
            return ev.meta_data.get(key[5:]) or ''
        if key in self.variables:
            try:
                value = self.variables[key]['evaluate'](op, order, ev)
            except Exception:
                logger.exception('Failed to process variable.')
                return ''
            if value is None:
                return ''
            return str(value)
        return ''

    def _resolve_layout_text_placeholders(self, text, op: OrderPosition, order: Order, ev, hidden_fields=None):
        if not text or '{' not in text:
            return text

        hidden_fields = hidden_fields or set()
        if not self.drop_emptied_placeholder_lines:
            def replace(match):
                key = match.group(1).strip()
                if self._canonical_layout_variable_key(key) in hidden_fields:
                    return ''
                return self._evaluate_layout_variable(key, op, order, ev)

            return LAYOUT_TEXT_PLACEHOLDER_RE.sub(replace, text)

        resolved_lines = []

        for original_line in text.splitlines():
            emptied_placeholder = False

            def replace(match):
                nonlocal emptied_placeholder
                key = match.group(1).strip()
                if self._canonical_layout_variable_key(key) in hidden_fields:
                    emptied_placeholder = True
                    return ''
                value = self._evaluate_layout_variable(key, op, order, ev)
                if value is None or not str(value).strip():
                    emptied_placeholder = True
                    return ''
                return str(value)

            resolved_line = LAYOUT_TEXT_PLACEHOLDER_RE.sub(replace, original_line)
            if (
                self.drop_emptied_placeholder_lines
                and drop_line_emptied_by_placeholder(original_line, resolved_line, emptied_placeholder)
            ):
                continue
            resolved_lines.append(resolved_line)

        return '\n'.join(resolved_lines)

    def _get_text_content(self, op: OrderPosition, order: Order, o: dict, inner=False):
        if o.get('locale', None) and not inner:
            with language(o['locale'], self.event.settings.region):
                return self._get_text_content(op, order, o, True)

        ev = self._get_ev(op, order)
        content = o.get('content')
        if content == 'item':
            content = 'event_name'

        if not content:
            return '(error)'
        if content == 'other':
            return self._resolve_layout_text_placeholders(
                o['text'],
                op,
                order,
                ev,
                hidden_fields=self._get_layout_hidden_fields(op),
            )
        elif content.startswith('productmeta:'):
            return op.product.meta_data.get(content[12:]) or ''
        elif content.startswith('meta:'):
            return ev.meta_data.get(content[5:]) or ''
        elif content in self.variables:
            try:
                return self.variables[content]['evaluate'](op, order, ev)
            except Exception:
                logger.exception('Failed to process variable.')
                return '(error)'
        return ''

    def _draw_imagearea(self, canvas: Canvas, op: OrderPosition, order: Order, o: dict):
        ev = self._get_ev(op, order)
        if not o['content'] or o['content'] not in self.images:
            image_file = None
        else:
            try:
                image_file = self.images[o['content']]['evaluate'](op, order, ev)
            except Exception:
                logger.exception('Failed to process variable.')
                image_file = None

        if image_file:
            # Only cache images that expose a stable, unique file name (e.g. Django
            # FieldFile objects backed by real storage paths, like uploaded attendee
            # photos or organizer logos). Per-attendee content varies by file identity,
            # so this still caches correctly across positions that share the same file,
            # while never risking a stale/incorrect image for content we can't identify.
            file_name = getattr(image_file, 'name', None)
            cache_key = f'imagearea_{file_name}_{o.get("width")}_{o.get("height")}' if file_name else None

            if not hasattr(self, '_image_cache'):
                self._image_cache = {}

            if cache_key and cache_key in self._image_cache:
                ir = self._image_cache[cache_key]
            else:
                ir = ThumbnailingImageReader(image_file)
                try:
                    ir.resize(float(o['width']) * mm, float(o['height']) * mm, 300)
                except Exception:
                    logger.exception('Can not resize image')
                    pass
                if cache_key:
                    self._image_cache[cache_key] = ir

            canvas.drawImage(
                image=ir,
                x=float(o['left']) * mm,
                y=float(o['bottom']) * mm,
                width=float(o['width']) * mm,
                height=float(o['height']) * mm,
                preserveAspectRatio=True,
                anchor='c',  # centered in frame
                mask='auto',
            )
        else:
            canvas.saveState()
            canvas.setFillColorRGB(0.8, 0.8, 0.8, alpha=1)
            canvas.rect(
                x=float(o['left']) * mm,
                y=float(o['bottom']) * mm,
                width=float(o['width']) * mm,
                height=float(o['height']) * mm,
                stroke=0,
                fill=1,
            )
            canvas.restoreState()

    @classmethod
    def _get_reshaper(cls):
        if not hasattr(cls, '_reshaper_instance'):
            configuration = {
                'delete_harakat': True,
                'support_ligatures': False,
            }
            cls._reshaper_instance = ArabicReshaper(configuration=configuration)
        return cls._reshaper_instance

    @staticmethod
    def _fit_fontsize_to_width(text, font_name, max_fontsize, width_mm, min_fontsize=4.0):
        if not text:
            return float(max_fontsize)

        lines = [line for line in text.splitlines() if line]
        if not lines:
            return float(max_fontsize)

        width_pt = float(width_mm) * mm
        size = float(max_fontsize)
        min_size = float(min_fontsize)
        while size > min_size:
            fits = True
            for line in lines:
                if pdfmetrics.stringWidth(line, font_name, size) > width_pt:
                    fits = False
                    break
            if fits:
                return size
            size -= 0.5
        return min_size

    def _draw_textarea(self, canvas: Canvas, op: OrderPosition, order: Order, o: dict):
        font = o['fontfamily']
        if o['bold']:
            font += ' B'
        if o['italic']:
            font += ' I'

        if not hasattr(self, '_style_cache'):
            self._style_cache = {}

        text_content = self._cached_text_content(op, order, o)
        if not str(text_content).strip():
            return

        # Currency symbol fallback
        ev = self._get_ev(op, order)
        if ev and hasattr(ev, 'currency'):
            with language(o.get('locale') or translation.get_language(), self.event.settings.region):
                target_locale = translation.get_language()
                target_locale = target_locale[:2] if target_locale else 'en'
                sym = get_currency_symbol(ev.currency, locale=target_locale)

            if sym and sym != ev.currency and sym in text_content and not font_supports_text(font, sym):
                text_content = re.sub(
                    r'(?<=\d)(\s*)' + re.escape(sym) + r'(?![a-zA-Z])',
                    lambda m: (m.group(1) if m.group(1) else '\u00A0') + ev.currency,
                    text_content
                )
                text_content = re.sub(
                    r'(?<![a-zA-Z])' + re.escape(sym) + r'(\s*)(?=\d)',
                    lambda m: ev.currency + (m.group(1) if m.group(1) else '\u00A0'),
                    text_content
                )

        requested_font = font
        font, text_content = resolve_textarea_font(font, text_content)

        fontsize = float(o['fontsize'])
        if o.get('autofit_width'):
            fontsize = self._fit_fontsize_to_width(text_content, font, fontsize, o['width'])

        style_key = (font, fontsize, tuple(o['color']), o['align'])
        if style_key in self._style_cache:
            style = self._style_cache[style_key]
        else:
            align_map = {'left': TA_LEFT, 'center': TA_CENTER, 'right': TA_RIGHT}
            style = ParagraphStyle(
                name=uuid.uuid4().hex,
                fontName=font,
                fontSize=fontsize,
                leading=fontsize,
                autoLeading='max',
                textColor=Color(o['color'][0] / 255, o['color'][1] / 255, o['color'][2] / 255),
                alignment=align_map[o['align']],
            )
            self._style_cache[style_key] = style

        text = conditional_escape(text_content).replace('\n', '<br/>\n')

        # reportlab does not support RTL, ligature-heavy scripts like Arabic. Therefore, we use ArabicReshaper
        # to resolve all ligatures and python-bidi to switch RTL texts.
        reshaper = self._get_reshaper()
        try:
            text = '<br/>'.join(get_display(reshaper.reshape(l)) for l in text.split('<br/>'))
        except Exception:
            logger.exception(f'Reshaping/Bidi fixes failed on string {repr(text)}')

        arabic_pattern = re.compile(r'([\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]+)')
        devanagari_pattern = re.compile(r'([\u0900-\u097F]+)')
        cjk_pattern = re.compile(r'([\u3000-\u303F\u3040-\u309F\u30A0-\u30FF\u31F0-\u31FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]+)')
        korean_pattern = re.compile(r'([\uAC00-\uD7AF\u1100-\u11FF\u3130-\u318F]+)')
        thai_pattern = re.compile(r'([\u0E00-\u0E7F]+)')
        hebrew_pattern = re.compile(r'([\u0590-\u05FF\uFB1D-\uFB4F]+)')

        if o.get('bold'):
            text = arabic_pattern.sub(r'<font name="NotoNaskhArabic B">\1</font>', text)
            text = devanagari_pattern.sub(r'<font name="NotoSansDevanagari B">\1</font>', text)
        else:
            text = arabic_pattern.sub(r'<font name="NotoNaskhArabic">\1</font>', text)
            text = devanagari_pattern.sub(r'<font name="NotoSansDevanagari">\1</font>', text)

        text = cjk_pattern.sub(r'<font name="NotoSansCJK">\1</font>', text)
        text = korean_pattern.sub(r'<font name="NotoSansKR">\1</font>', text)
        text = thai_pattern.sub(r'<font name="NotoSansThai">\1</font>', text)
        text = hebrew_pattern.sub(r'<font name="NotoSansHebrew">\1</font>', text)
        text = cover_missing_glyphs(text, font, requested_font)

        p = Paragraph(text, style=style)
        w, h = p.wrapOn(canvas, float(o['width']) * mm, 1000 * mm)
        # p_size = p.wrap(float(o['width']) * mm, 1000 * mm)
        ad = getAscentDescent(font, fontsize)
        canvas.saveState()
        # The ascent/descent offsets here are not really proven to be correct, they're just empirical values to get
        # reportlab render similarly to browser canvas.
        if o.get('downward', False):
            canvas.translate(float(o['left']) * mm, float(o['bottom']) * mm)
            canvas.rotate(o.get('rotation', 0) * -1)
            p.drawOn(canvas, 0, -h - ad[1] / 2)
        else:
            canvas.translate(float(o['left']) * mm, float(o['bottom']) * mm + h)
            canvas.rotate(o.get('rotation', 0) * -1)
            p.drawOn(canvas, 0, -h - ad[1])
        canvas.restoreState()

    def _cached_text_content(self, op: OrderPosition, order: Order, o: dict):
        key = '_eventyay_resolved_text_content'
        if key not in o:
            o[key] = self._get_text_content(op, order, o) or ''
        return o[key]

    def layout_object_is_empty(self, op: OrderPosition, order: Order, obj):
        if obj.get('type') != 'textarea':
            return False
        return not str(self._cached_text_content(op, order, obj)).strip()

    def _page_size_mm(self):
        bg_pdf = getattr(self, 'bg_pdf', None)
        if not bg_pdf:
            return None
        bg_page = bg_pdf.pages[0]
        width_pt = float(bg_page.mediabox[2] - bg_page.mediabox[0])
        height_pt = float(bg_page.mediabox[3] - bg_page.mediabox[1])
        if bg_page.get('/Rotate') in (90, 270):
            width_pt, height_pt = height_pt, width_pt
        return width_pt / mm, height_pt / mm

    def layout_for_page(self, order: Order, op: OrderPosition):
        return apply_layout_flow(
            self.layout,
            lambda obj: self.layout_object_is_empty(op, order, obj),
            implicit_groups=self.implicit_flow_groups,
            page_size_mm=self._page_size_mm(),
        )

    def draw_page(self, canvas: Canvas, order: Order, op: OrderPosition, show_page=True):
        if self.bg_pdf:
            bg_page = self.bg_pdf.pages[0]
            page_size = (
                bg_page.mediabox[2] - bg_page.mediabox[0],
                bg_page.mediabox[3] - bg_page.mediabox[1],
            )
            if bg_page.get('/Rotate') in (90, 270):
                page_size = page_size[::-1]
            canvas.setPageSize(page_size)

        for o in self.layout_for_page(order, op):
            if o['type'] == 'barcodearea':
                self._draw_barcodearea(canvas, op, o)
            elif o['type'] == 'imagearea':
                self._draw_imagearea(canvas, op, order, o)
            elif o['type'] == 'textarea':
                self._draw_textarea(canvas, op, order, o)
            elif o['type'] == 'poweredby':
                self._draw_poweredby(canvas, op, o)
        if show_page:
            canvas.showPage()

    def merge_foreground_buffer(self, buffer):
        buffer.seek(0)
        fg_pdf = PdfWriter(clone_from=PdfReader(buffer, strict=False))
        if not self.bg_pdf:
            return list(fg_pdf.pages)
        bg_page = self.bg_pdf.pages[0]
        for page in fg_pdf.pages:
            page.merge_page(bg_page, over=False)
        return list(fg_pdf.pages)

    def render_background(self, buffer, title=_('Ticket')):
        if settings.PDFTK:
            buffer.seek(0)
            with tempfile.TemporaryDirectory() as d:
                with open(os.path.join(d, 'back.pdf'), 'wb') as f:
                    f.write(self.bg_bytes)
                with open(os.path.join(d, 'front.pdf'), 'wb') as f:
                    f.write(buffer.read())
                subprocess.run(
                    [
                        settings.PDFTK,
                        os.path.join(d, 'front.pdf'),
                        'background',
                        os.path.join(d, 'back.pdf'),
                        'output',
                        os.path.join(d, 'out.pdf'),
                        'compress',
                    ],
                    check=True,
                )
                with open(os.path.join(d, 'out.pdf'), 'rb') as f:
                    return BytesIO(f.read())
        else:
            output = PdfWriter()
            for page in self.merge_foreground_buffer(buffer):
                output.add_page(page)

            output.add_metadata(
                {
                    '/Title': str(title),
                    '/Creator': 'pretix',
                }
            )
            outbuffer = BytesIO()
            output.write(outbuffer)
            outbuffer.seek(0)
            return outbuffer


def correct_page_media_box(page):
    import pypdf
    from pypdf.generic import NameObject, RectangleObject

    if page.rotation != 0:
        page.transfer_rotation_to_content()
    media_box = page.mediabox
    trsf = pypdf.Transformation()
    if media_box.bottom != 0:
        trsf = trsf.translate(0, -media_box.bottom)
    if media_box.left != 0:
        trsf = trsf.translate(-media_box.left, 0)
    page.add_transformation(trsf, False)
    for box in ('/MediaBox', '/CropBox', '/BleedBox', '/TrimBox', '/ArtBox'):
        if box in page:
            rect = RectangleObject(page[box])
            pt1 = trsf.apply_on(rect.lower_left)
            pt2 = trsf.apply_on(rect.upper_right)
            page[NameObject(box)] = RectangleObject(
                (
                    min(pt1[0], pt2[0]),
                    min(pt1[1], pt2[1]),
                    max(pt1[0], pt2[0]),
                    max(pt1[1], pt2[1]),
                )
            )
