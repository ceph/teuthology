import functools
import logging
import re
import requests

from teuthology.config import config

log = logging.getLogger(__name__)

# Our container images use a certain base image and flavor by default; those
# values are reflected below. If different values are used, they are appended
# to the image tag.
DEFAULT_CONTAINER_BASE = 'centos:9'
DEFAULT_CONTAINER_FLAVOR = 'default'

MANIFEST_ACCEPT = ', '.join([
    'application/vnd.oci.image.index.v1+json',
    'application/vnd.oci.image.manifest.v1+json',
    'application/vnd.docker.distribution.manifest.list.v2+json',
    'application/vnd.docker.distribution.manifest.v2+json',
])
REQUEST_TIMEOUT = 30


def _is_domain(component: str) -> bool:
    """
    Follow the same convention as docker/podman: the first path component of
    an image reference is a registry host if it contains a '.' or a ':' (a
    port), or is 'localhost'.
    """
    return '.' in component or ':' in component or component == 'localhost'


def split_container_image(image: str):
    """
    Split a fully-qualified image reference into (domain, repository, ref).

    'example.com:5000/a/b/c:tag' -> ('example.com:5000', 'a/b/c', 'tag')
    'example.com/org/image@sha256:abc' -> ('example.com', 'org/image', 'sha256:abc')
    """
    if '@' in image:
        name, ref = image.split('@', 1)
    else:
        name, sep, ref = image.rpartition(':')
        if not sep or '/' in ref:
            raise ValueError(f"Container image spec missing tag: {image}")
    domain, sep, repo = name.partition('/')
    if not sep or not repo or not _is_domain(domain):
        raise ValueError(f"Container image spec missing registry: {image}")
    return domain, repo, ref


def resolve_container_image(image: str):
    """
    Given an image locator that is potentially incomplete, construct a
    qualified version. Missing parts are filled in from the
    'container_image_repo' config option (default:
    'quay.ceph.io/ceph-ci/ceph'):

    ':tag' -> 'quay.ceph.io/ceph-ci/ceph:tag'
    'image:tag' -> 'quay.ceph.io/ceph-ci/image:tag'
    'org/image:tag' -> 'quay.ceph.io/org/image:tag'
    'example.com/org/image:tag' -> 'example.com/org/image:tag'
    'example.com:5000/a/b/image:tag' -> 'example.com:5000/a/b/image:tag'
    """
    name, sep, tag = image.rpartition(':')
    if not sep or '/' in tag:
        raise ValueError(f"Container image spec missing tag: {image}")
    default_repo = config.container_image_repo
    default_domain = default_repo.split('/', 1)[0]
    if not name:
        name = default_repo
    elif '/' not in name:
        name = f"{default_repo.rsplit('/', 1)[0]}/{name}"
    elif not _is_domain(name.split('/', 1)[0]):
        name = f"{default_domain}/{name}"
    return f"{name}:{tag}"


def _bearer_token(challenge: str):
    """
    Given a 'WWW-Authenticate: Bearer realm=...,service=...,scope=...' header,
    request an anonymous token from the realm.
    """
    params = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
    realm = params.pop('realm', None)
    if not realm:
        return None
    resp = requests.get(realm, params=params, timeout=REQUEST_TIMEOUT)
    if not resp.ok:
        return None
    body = resp.json()
    return body.get('token') or body.get('access_token')


@functools.lru_cache()
def container_image_exists(image: str) -> bool:
    """
    Use the OCI Distribution API, which any standard container registry
    implements, to check for the existence of a container image.

    Returns False only if the registry reports that the image does not exist.
    If existence can't be determined (e.g. the registry requires credentials,
    or is unreachable), a warning is logged and True is returned, so that
    jobs aren't blocked by registries we can't query.
    """
    try:
        domain, repo, ref = split_container_image(
            resolve_container_image(image) if '@' not in image else image
        )
    except ValueError as exc:
        log.warning(f"Not checking for container image: {exc}")
        return True
    if domain == 'docker.io':
        domain = 'registry-1.docker.io'
        if '/' not in repo:
            repo = f"library/{repo}"
    url = f"https://{domain}/v2/{repo}/manifests/{ref}"
    headers = {'Accept': MANIFEST_ACCEPT}
    log.info(f"Checking for container existence at: {url}")
    try:
        resp = requests.head(url, headers=headers, timeout=REQUEST_TIMEOUT)
        challenge = resp.headers.get('WWW-Authenticate', '')
        if resp.status_code == 401 and challenge.lower().startswith('bearer'):
            token = _bearer_token(challenge)
            if token:
                headers['Authorization'] = f"Bearer {token}"
                resp = requests.head(
                    url, headers=headers, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        log.warning(f"Could not check for container image {image}: {exc}")
        return True
    if resp.ok:
        return True
    if resp.status_code == 404:
        return False
    log.warning(
        f"Could not check for container image {image}: "
        f"HTTP {resp.status_code} from {url}"
    )
    return True


def container_image_for_hash(hash: str, flavor='default', base_image='centos:9'):
    """
    Given a sha1 and optionally a base image and flavor, attempt to return a container image locator.
    """
    tag = hash
    if base_image != DEFAULT_CONTAINER_BASE:
        tag = f"{tag}-{base_image.replace(':', '-')}"
    if flavor != DEFAULT_CONTAINER_FLAVOR:
        tag = f"{tag}-{flavor}"
    image_spec = resolve_container_image(f":{tag}")
    if container_image_exists(image_spec):
        return image_spec
    else:
        log.error(f"Container image not found for hash '{hash}'")
