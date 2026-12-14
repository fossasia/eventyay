import re

from django.conf import settings


def set_cookie_without_samesite(request, response, key, *args, **kwargs):
    assert 'samesite' not in kwargs
    response.set_cookie(key, *args, **kwargs)
    is_secure = kwargs.get('secure', False) or request.scheme == 'https' or settings.SITE_URL.startswith('https://')
    if not is_secure:
        # https://www.chromestatus.com/feature/5633521622188032
        return
    if should_send_same_site_none(request.headers.get('User-Agent', '')):
        # Chromium is rolling out SameSite=Lax as a default
        # https://www.chromestatus.com/feature/5088147346030592
        # This however breaks all eventyay-in-an-iframe things, such as the eventyay Widget.
        # Sadly, this means we need to forcefully set SameSite=None and rely on our other
        # CSRF protections to be working.
        response.cookies[key]['samesite'] = 'None'
        # This will only work on secure cookies as well
        # https://www.chromestatus.com/feature/5633521622188032
        response.cookies[key]['secure'] = is_secure


# Based on https://www.chromium.org/updates/same-site/incompatible-clients
# Copyright 2019 Google LLC.
# SPDX-License-Identifier: Apache-2.0


def should_send_same_site_none(useragent):
    # Don’t send `SameSite=None` to known incompatible clients or parse oversized headers.
    if len(useragent) > 1024:
        return False
    return not has_web_kit_same_site_bug(useragent) and not drops_unrecognized_same_site_cookies(useragent)


def has_web_kit_same_site_bug(useragent):
    return is_ios_version(12, useragent) or (
        is_macosx_version(10, 14, useragent) and (is_safari(useragent) or is_mac_embedded_browser(useragent))
    )


def drops_unrecognized_same_site_cookies(useragent):
    if is_uc_browser(useragent):
        return not is_uc_browser_version_at_least(12, 13, 2, useragent)
    return (
        is_chromium_based(useragent)
        and is_chromium_version_at_least(51, useragent)
        and not is_chromium_version_at_least(67, useragent)
    )


# Regex parsing of User-Agent string. (See note above!)
RE_CHROMIUM = re.compile(r'Chrom(e|ium)')
RE_CHROMIUM_VERSION = re.compile(r'Chrom(?:e|ium)[ /]([0-9]+)')
RE_UC_VERSION = re.compile(r'UC[ ]?Browser/([0-9]+)\.([0-9]+)\.([0-9]+)')
RE_WEBKIT_PLATFORM = re.compile(r'\(([^()]*)\) AppleWebKit/')
RE_IOS_VERSION = re.compile(r'\bOS ([0-9]+)')
RE_MAC_VERSION = re.compile(r'\bMac OS X ([0-9]+)_([0-9]+)')
RE_MAC_EMBEDDED = re.compile(
    r'^Mozilla/[.0-9]+ \(Macintosh;.*Mac OS X [_0-9]+\) AppleWebKit/[.0-9]+ \(KHTML, '
    r'like Gecko\)$'
)


def is_ios_version(major, useragent):
    for platform in RE_WEBKIT_PLATFORM.finditer(useragent):
        device, separator, system = platform.group(1).partition('; ')
        if separator and device.startswith('iP') and system.startswith('CPU '):
            version = RE_IOS_VERSION.search(system)
            if version and version.group(1) == str(major):
                return True
    return False


def is_macosx_version(major, minor, useragent):
    for platform in RE_WEBKIT_PLATFORM.finditer(useragent):
        device, separator, system = platform.group(1).partition('; ')
        if separator and device == 'Macintosh':
            version = RE_MAC_VERSION.search(system)
            if version and version.groups() == (str(major), str(minor)):
                return True
    return False


def is_safari(useragent):
    _, separator, suffix = useragent.partition('Version/')
    return bool(separator and ' Safari/' in suffix and not is_chromium_based(useragent))


def is_mac_embedded_browser(useragent):
    return RE_MAC_EMBEDDED.search(useragent)


def is_chromium_based(useragent):
    return RE_CHROMIUM.search(useragent)


def is_chromium_version_at_least(major, useragent):
    # Extract digits from first capturing group.
    match = RE_CHROMIUM_VERSION.search(useragent)
    if not match:
        return False
    version = int(match.group(1))
    return version >= major


def is_uc_browser(useragent):
    return 'UCBrowser/' in useragent


def is_uc_browser_version_at_least(major, minor, build, useragent):
    match = RE_UC_VERSION.search(useragent)
    if not match:
        return False
    major_version, minor_version, build_version = map(int, match.groups())
    if major_version != major:
        return major_version > major
    if minor_version != minor:
        return minor_version > minor
    return build_version >= build
