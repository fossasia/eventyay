import pytest

from eventyay.helpers.thumb import get_sizes


def test_crop_avoids_horizontal_stretch_when_source_is_narrower_than_target():
    scale, crop = get_sizes('60x60^', (40, 100))
    assert scale == (40, 100)
    assert crop == (0, 30, 40, 70)


def test_crop_avoids_vertical_stretch_when_source_is_shorter_than_target():
    scale, crop = get_sizes('60x60^', (100, 40))
    assert scale == (100, 40)
    assert crop == (30, 0, 70, 40)


def test_crop_preserves_target_aspect_ratio_when_one_target_dimension_is_larger():
    scale, crop = get_sizes('200x50^', (100, 100))
    assert scale == (100, 100)
    assert crop == (0, 37, 100, 62)

    scale, crop = get_sizes('50x200^', (100, 100))
    assert scale == (100, 100)
    assert crop == (37, 0, 62, 100)


def test_crop_downscales_images_larger_than_target():
    scale, crop = get_sizes('60x60^', (300, 200))
    assert scale == (90, 60)
    assert crop == (15, 0, 75, 60)


def test_crop_does_not_upscale_small_images():
    scale, crop = get_sizes('100x100^', (40, 80))
    assert scale == (40, 80)
    assert crop == (0, 0, 40, 80)


@pytest.mark.parametrize(
    ('size', 'imgsize'),
    [
        ('5000x1^', (1000, 1000)),
        ('1x5000^', (1000, 1000)),
    ],
)
def test_crop_never_returns_empty_dimensions_for_extreme_aspect_ratios(size, imgsize):
    _, crop = get_sizes(size, imgsize)
    assert crop[2] > crop[0]
    assert crop[3] > crop[1]


@pytest.mark.parametrize(
    ('size', 'imgsize'),
    [
        ('60x60^', (40, 100)),
        ('60x60^', (100, 40)),
        ('200x50^', (100, 100)),
        ('50x200^', (100, 100)),
        ('60x60^', (300, 200)),
        ('100x100^', (40, 80)),
    ],
)
def test_crop_box_stays_inside_scaled_image(size, imgsize):
    scale, crop = get_sizes(size, imgsize)
    width, height = scale
    assert 0 <= crop[0] < crop[2] <= width
    assert 0 <= crop[1] < crop[3] <= height
