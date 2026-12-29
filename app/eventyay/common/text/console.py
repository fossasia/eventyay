UD = '│'
LR = '─'
SEPARATORS = {
    (False, True, True, False): '┬',
    (True, False, False, True): '┴',
    (False, False, True, True): '┤',
    (True, True, False, False): '├',
    (False, True, False, True): '┼',
    (True, False, True, False): '┼',
}


def get_separator(*args):
    """(upright, downright, downleft, upleft): Tuple[bool] -> separator:

    str.
    """
    if sum(args) >= 3:
        return '┼'
    if sum(args) == 1:
        return ('└', '┌', '┐', '┘')[args.index(True)]
    return SEPARATORS[tuple(args)]
