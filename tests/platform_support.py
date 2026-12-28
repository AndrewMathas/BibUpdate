"""Capability checks shared by filesystem tests on hosted and local runners."""
import errno


def create_symlink(test, link, target):
    """Skip unsupported symlink operations without hiding ordinary test errors."""
    try:
        link.symlink_to(target)
    except NotImplementedError as error:
        test.skipTest('Symlinks unavailable: %s' % error)
    except OSError as error:
        if getattr(error, 'winerror', None) == 1314 or error.errno in (
            errno.ENOSYS, errno.ENOTSUP,
        ):
            test.skipTest('Symlinks unavailable: %s' % error)
        raise
    return link
