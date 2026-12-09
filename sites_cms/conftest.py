"""Fixtures shared by every app's tests.

pytest-django already provides `client`, `admin_client`, `admin_user`,
`settings` and `db`. Add project-wide fixtures here; keep app-specific ones
in that app's own tests folder.
"""

import pytest

from blog.models import BlogPage, get_blog_index


@pytest.fixture
def blog_index(db):
    return get_blog_index()


@pytest.fixture
def make_post(blog_index):
    def make(title, live=True, **fields):
        post = BlogPage(title=title, live=live, **fields)
        blog_index.add_child(instance=post)
        revision = post.save_revision()
        if live:
            revision.publish()
        return post

    return make
