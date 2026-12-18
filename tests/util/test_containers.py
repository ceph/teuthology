import pytest
import requests

from unittest.mock import patch, Mock

from teuthology.util import containers


@pytest.fixture(autouse=True)
def clear_cache():
    containers.container_image_exists.cache_clear()
    containers.shaman_container_images.cache_clear()
    yield
    containers.container_image_exists.cache_clear()
    containers.shaman_container_images.cache_clear()


@pytest.mark.parametrize(
    'input, expected',
    [
        (':hash', 'quay.ceph.io/ceph-ci/ceph:hash'),
        ('image:hash', 'quay.ceph.io/ceph-ci/image:hash'),
        ('org/image:hash', 'quay.ceph.io/org/image:hash'),
        ('example.com/org/image:hash', 'example.com/org/image:hash'),
        ('example.com/a/b/c/image:hash', 'example.com/a/b/c/image:hash'),
        ('example.com:5000/org/image:hash', 'example.com:5000/org/image:hash'),
        ('localhost/image:hash', 'localhost/image:hash'),
        ('image', ValueError),
        ('org/image', ValueError),
        ('domain.net/org/image', ValueError),
        ('domain.net:5000/org/image', ValueError),
    ]
)
def test_resolve_container_image(input, expected):
    if isinstance(expected, str):
        assert expected == containers.resolve_container_image(input)
    else:
        with pytest.raises(expected):
            containers.resolve_container_image(input)


def test_resolve_container_image_custom_repo():
    with patch.object(
        containers.config, 'container_image_repo',
        'registry.example.com/a/b/ceph', create=True,
    ):
        resolve = containers.resolve_container_image
        assert resolve(':tag') == 'registry.example.com/a/b/ceph:tag'
        assert resolve('img:tag') == 'registry.example.com/a/b/img:tag'
        assert resolve('org/img:tag') == 'registry.example.com/org/img:tag'


@pytest.mark.parametrize(
    'input, expected',
    [
        ('example.com/org/image:tag', ('example.com', 'org/image', 'tag')),
        ('example.com:5000/a/b/c:tag', ('example.com:5000', 'a/b/c', 'tag')),
        ('example.com/org/image@sha256:abc',
         ('example.com', 'org/image', 'sha256:abc')),
        ('org/image:tag', ValueError),
        ('example.com/org/image', ValueError),
    ]
)
def test_split_container_image(input, expected):
    if isinstance(expected, tuple):
        assert expected == containers.split_container_image(input)
    else:
        with pytest.raises(expected):
            containers.split_container_image(input)


def resp(status, headers=None, json=None):
    m = Mock(status_code=status, ok=200 <= status < 300, headers=headers or {})
    m.json.return_value = json or {}
    return m


@pytest.mark.parametrize(
    'image, url',
    [
        ('example.com/org/image:tag',
         'https://example.com/v2/org/image/manifests/tag'),
        ('example.com:5000/a/b/image:tag',
         'https://example.com:5000/v2/a/b/image/manifests/tag'),
        (':tag', 'https://quay.ceph.io/v2/ceph-ci/ceph/manifests/tag'),
        ('docker.io/ubuntu:22.04',
         'https://registry-1.docker.io/v2/library/ubuntu/manifests/22.04'),
    ]
)
def test_container_image_exists_url(image, url):
    with patch('teuthology.util.containers.requests.head') as m_head:
        m_head.return_value = resp(200)
        assert containers.container_image_exists(image) is True
        m_head.assert_called_once()
        assert m_head.call_args.args[0] == url


@pytest.mark.parametrize(
    'status, expected',
    [(200, True), (404, False), (403, True), (500, True)]
)
def test_container_image_exists_status(status, expected):
    with patch('teuthology.util.containers.requests.head') as m_head:
        m_head.return_value = resp(status)
        assert containers.container_image_exists('example.com/o/i:t') is expected


def test_container_image_exists_anonymous_token():
    challenge = ('Bearer realm="https://example.com/token",'
                 'service="example.com",scope="repository:o/i:pull"')
    with patch('teuthology.util.containers.requests.head') as m_head, \
            patch('teuthology.util.containers.requests.get') as m_get:
        m_head.side_effect = [
            resp(401, headers={'WWW-Authenticate': challenge}),
            resp(404),
        ]
        m_get.return_value = resp(200, json={'token': 'abc'})
        assert containers.container_image_exists('example.com/o/i:t') is False
        m_get.assert_called_once_with(
            'https://example.com/token',
            params={'service': 'example.com', 'scope': 'repository:o/i:pull'},
            timeout=containers.REQUEST_TIMEOUT,
        )
        assert m_head.call_args.kwargs['headers']['Authorization'] == 'Bearer abc'


def test_container_image_exists_unauthorized():
    challenge = 'Bearer realm="https://example.com/token"'
    with patch('teuthology.util.containers.requests.head') as m_head, \
            patch('teuthology.util.containers.requests.get') as m_get:
        m_head.return_value = resp(401, headers={'WWW-Authenticate': challenge})
        m_get.return_value = resp(401)
        assert containers.container_image_exists('example.com/o/i:t') is True


def test_container_image_exists_unreachable():
    with patch('teuthology.util.containers.requests.head') as m_head:
        m_head.side_effect = requests.ConnectionError('nope')
        assert containers.container_image_exists('example.com/o/i:t') is True


def test_container_image_exists_unparseable():
    with patch('teuthology.util.containers.requests.head') as m_head:
        assert containers.container_image_exists('image') is True
        m_head.assert_not_called()


@pytest.mark.parametrize(
    'hash, flavor, base_image, rci_input',
    [
        ('hash', 'flavor', 'base-image', ':hash-base-image-flavor'),
        ('hash', 'default', 'centos:9', ':hash'),
        ('hash', 'default', 'rockylinux-10', ':hash-rockylinux-10'),
    ]
)
def test_container_image_for_hash(hash, flavor, base_image, rci_input):
    with patch('teuthology.util.containers.resolve_container_image') as m_rci:
        with patch('teuthology.util.containers.container_image_exists'):
            containers.container_image_for_hash(hash, flavor, base_image)
            m_rci.assert_called_once_with(rci_input)


IMAGE = 'quay.ceph.io/ceph-ci/ceph:hash'


@pytest.mark.parametrize(
    'builds, expected',
    [
        ([], frozenset()),
        # builds from before shaman reported containers, or another flavor's
        ([{'flavor': 'default', 'container_image': None}], frozenset()),
        ([{'flavor': 'default'}], frozenset()),
        ([{'flavor': 'debug', 'container_image': IMAGE}], frozenset()),
        # reported, but none named yet
        ([{'flavor': 'default', 'container_image': ''}], frozenset()),
        ([{'flavor': 'default', 'container_image': ''},
          {'flavor': 'default', 'container_image': IMAGE},
          {'flavor': 'default', 'container_image': None}], frozenset([IMAGE])),
    ]
)
def test_shaman_container_images(builds, expected):
    with patch('teuthology.util.containers.requests.get') as m_get:
        m_get.return_value = resp(200, json=builds)
        assert containers.shaman_container_images('main', 'hash') == expected
        assert m_get.call_args.args[0] == \
            'https://shaman.ceph.com/api/builds/ceph/main/hash/'


@pytest.mark.parametrize(
    'side_effect',
    [requests.ConnectionError('nope'), ValueError('not json')]
)
def test_shaman_container_images_unknown(side_effect):
    with patch('teuthology.util.containers.requests.get') as m_get:
        m_get.side_effect = side_effect
        assert containers.shaman_container_images('main', 'hash') == frozenset()


@pytest.mark.parametrize(
    'pushed, exists, expected, asks_registry',
    [
        # shaman lists the image
        (frozenset([IMAGE]), None, IMAGE, False),
        # shaman lists none, or only other images: the registry decides
        (frozenset(), True, IMAGE, True),
        (frozenset(), False, None, True),
        (frozenset([IMAGE + '-rockylinux-10']), False, None, True),
    ]
)
def test_container_image_for_hash_asks_shaman_first(
        pushed, exists, expected, asks_registry):
    with patch('teuthology.util.containers.shaman_container_images',
               return_value=pushed) as m_shaman, \
            patch('teuthology.util.containers.container_image_exists',
                  return_value=exists) as m_exists:
        assert containers.container_image_for_hash('hash', branch='main') == expected
        m_shaman.assert_called_once_with('main', 'hash', 'default')
        assert m_exists.called is asks_registry


def test_container_image_for_hash_without_branch():
    with patch('teuthology.util.containers.shaman_container_images') as m_shaman, \
            patch('teuthology.util.containers.container_image_exists',
                  return_value=True):
        assert containers.container_image_for_hash('hash') == IMAGE
        m_shaman.assert_not_called()
