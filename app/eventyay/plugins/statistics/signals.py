from eventyay.base.signals import (
    order_approved,
    order_canceled,
    order_changed,
    order_denied,
    order_expired,
    order_modified,
    order_paid,
    order_placed,
    order_split,
)


def clear_cache(sender, *args, **kwargs):
    suffixes = ['all']
    if getattr(sender, 'has_subevents', False):
        suffixes.extend([str(pk) for pk in sender.subevents.values_list('pk', flat=True)])

    prefixes = (
        'statistics_obd_data',
        'statistics_obp_data',
        'statistics_obd_data_v2_',
        'statistics_obp_data_v2_',
        'statistics_rev_data',
    )
    sender.cache.delete_many(
        [f'{prefix}{suffix}' for prefix in prefixes for suffix in suffixes]
    )


order_placed.connect(clear_cache)
order_paid.connect(clear_cache)
order_canceled.connect(clear_cache)
order_expired.connect(clear_cache)
order_modified.connect(clear_cache)
# Reactivation of a canceled order emits order_approved, not order_placed.
order_approved.connect(clear_cache)
order_denied.connect(clear_cache)
order_changed.connect(clear_cache)
order_split.connect(clear_cache)
