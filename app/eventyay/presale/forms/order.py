from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from eventyay.base.models import Quota
from eventyay.base.models.tax import TaxedPrice
from eventyay.base.services.pricing import get_price
from eventyay.base.services.quotas import QuotaAvailability
from eventyay.base.templatetags.money import money_filter


class OrderPositionChangeForm(forms.Form):
    productvar = forms.ChoiceField(
        label=_('Product'),
        required=False,
    )

    def __init__(self, *args, **kwargs):
        instance = kwargs.pop('instance')
        invoice_address = kwargs.pop('invoice_address')
        initial = kwargs.get('initial', {})
        event = kwargs.pop('event')
        quota_cache = kwargs.pop('quota_cache', None)
        if quota_cache is None:
            quota_cache = {}
        kwargs['initial'] = initial
        if instance.variation_id:
            initial['productvar'] = f'{instance.product_id}-{instance.variation_id}'
        else:
            initial['productvar'] = f'{instance.product_id}'

        super().__init__(*args, **kwargs)

        choices = []

        i = instance.product
        pname = str(i.name)
        variations = list(i.variations.all())
        legacy_event_setting = event.settings.get('change_allow_user_variation', as_type=bool, default=False)

        if not variations:
            choices.append((str(i.pk), '%s' % pname))
            self.fields['productvar'].disabled = True
            self.fields['productvar'].help_text = _('No other variations of this product exist.')
        elif not (instance.product.allow_user_variation_change or legacy_event_setting):
            if instance.variation_id:
                current_label = f'{i.name} – {instance.variation.value}'
                choices.append((f'{i.pk}-{instance.variation_id}', current_label))
            else:
                choices.append((str(i.pk), '%s' % pname))
            self.fields['productvar'].disabled = True
            self.fields['productvar'].help_text = _('The organizer does not allow changing variations for this product.')
        else:
            current_quotas = instance.variation.quotas.all() if instance.variation else instance.product.quotas.all()
            qa = QuotaAvailability()
            for v in variations:
                qa.queue(*(q for q in v.quotas.all() if q.pk not in quota_cache))
            qa.compute()
            quota_cache.update({q.pk: r for q, r in qa.results.items()})

            for v in variations:
                label = f'{i.name} – {v.value}'
                if instance.variation_id == v.id:
                    choices.append((f'{i.pk}-{v.pk}', label))
                    continue

                if not v.active:
                    continue

                q_res = [
                    quota_cache[q.pk][0] != Quota.AVAILABILITY_OK for q in v.quotas.all() if q not in current_quotas
                ]
                if not v.quotas.all() or (q_res and any(q_res)):
                    continue

                new_price = get_price(
                    i,
                    v,
                    voucher=instance.voucher,
                    subevent=instance.subevent,
                    invoice_address=invoice_address,
                )
                current_price = TaxedPrice(
                    tax=instance.tax_value,
                    gross=instance.price,
                    net=instance.price - instance.tax_value,
                    name=instance.tax_rule.name if instance.tax_rule else '',
                    rate=instance.tax_rate,
                )
                if new_price.gross < current_price.gross and event.settings.change_allow_user_price == 'gte':
                    continue
                if new_price.gross <= current_price.gross and event.settings.change_allow_user_price == 'gt':
                    continue
                if new_price.gross != current_price.gross and event.settings.change_allow_user_price == 'eq':
                    continue

                if new_price.gross < current_price.gross:
                    if event.settings.display_net_prices:
                        label += ' (- {} {})'.format(
                            money_filter(current_price.gross - new_price.gross, event.currency),
                            _('plus taxes'),
                        )
                    else:
                        label += ' (- {})'.format(money_filter(current_price.gross - new_price.gross, event.currency))
                elif current_price.gross < new_price.gross:
                    if event.settings.display_net_prices:
                        label += ' ({}{} {})'.format(
                            '+ ' if current_price.gross != Decimal('0.00') else '',
                            money_filter(new_price.gross - current_price.gross, event.currency),
                            _('plus taxes'),
                        )
                    else:
                        label += ' ({}{})'.format(
                            '+ ' if current_price.gross != Decimal('0.00') else '',
                            money_filter(new_price.gross - current_price.gross, event.currency),
                        )

                choices.append((f'{i.pk}-{v.pk}', label))

            if not choices:
                if instance.variation_id:
                    current_label = f'{i.name} – {instance.variation.value}'
                    choices.append((f'{i.pk}-{instance.variation_id}', current_label))
                else:
                    choices.append((str(i.pk), '%s' % pname))
                self.fields['productvar'].disabled = True
                self.fields['productvar'].help_text = _(
                    'No other variation of this product is currently available for you.'
                )

        self.fields['productvar'].choices = choices
