def position_matches_checkin_filter(
    position,
    *,
    enabled: bool,
    not_checked_in: bool,
    list_ids,
) -> bool:
    if not enabled:
        return True

    checkin_list_ids = {checkin.list_id for checkin in position.checkins.all()}
    list_id_set = set(list_ids or ())

    if not_checked_in and not checkin_list_ids:
        return True
    if list_id_set and (checkin_list_ids & list_id_set):
        return True
    if not not_checked_in:
        return bool(checkin_list_ids)
    return False
