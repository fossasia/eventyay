# Upper bound that keeps the derived SQL OFFSET well inside a signed bigint.
MAX_PAGE_NUMBER = 1_000_000


def get_page_number(request) -> int:
    """
    Return the ``page`` query parameter as a number that is safe to build a queryset slice from.

    Missing or non-numeric values and values below 1 fall back to the first page.
    """
    try:
        page = int(request.GET.get('page', '1'))
    except ValueError:
        return 1
    return min(max(page, 1), MAX_PAGE_NUMBER)
