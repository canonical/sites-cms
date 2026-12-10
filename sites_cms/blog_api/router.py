"""Read-only blog endpoints for the websites, under /api/v3/blog/.

Anonymous only: a session cookie or API token never shows more than live,
public posts.
"""

from typing import Annotated, Literal

from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router
from ninja.decorators import decorate_view
from ninja.pagination import paginate
from wagtail.api.v3.auth import AllowAnonymous
from wagtail.api.v3.pagination import WagtailLimitOffsetPagination

from blog.models import Author, Category, Group, Tag
from blog_api.http import cacheable, only_params
from blog_api.queries import (
    PostFilter,
    ScopeFilter,
    live_posts,
    post_summaries,
    related_posts,
)
from blog_api.schemas import (
    AuthorOut,
    GroupDetailOut,
    PostDetailOut,
    PostOut,
    SitemapEntryOut,
    TermDetailOut,
)

router = Router(tags=["blog"], auth=[AllowAnonymous()])

SCOPE_FILTERS = tuple(ScopeFilter.model_fields)
POST_FILTERS = tuple(PostFilter.model_fields)


@router.get("/posts/", response=list[PostOut], operation_id="blog_posts")
@decorate_view(
    only_params(*POST_FILTERS, "limit", "offset", "include"), cacheable
)
@paginate(WagtailLimitOffsetPagination)
def list_posts(
    request,
    filters: Query[PostFilter],
    include: Literal["body"] | None = None,
):
    """Posts, newest first. `include=body` adds each post's body."""
    return filters.filter(post_summaries())


@router.get("/posts/{slug}/", response=PostDetailOut, operation_id="blog_post")
@decorate_view(only_params(*SCOPE_FILTERS), cacheable)
def get_post(request, slug: str, filters: Query[ScopeFilter]):
    """One post. Scope filters bound it: a post outside them is not found."""
    return get_object_or_404(filters.filter(post_summaries()), slug=slug)


@router.get(
    "/posts/{slug}/related/",
    response=list[PostOut],
    operation_id="blog_related_posts",
)
@decorate_view(only_params(*SCOPE_FILTERS, "limit"), cacheable)
def list_related_posts(
    request,
    slug: str,
    filters: Query[ScopeFilter],
    limit: Annotated[int, Field(ge=1, le=10)] = 4,
):
    """Posts sharing the most tags with this one, newest first on a tie."""
    posts = filters.filter(post_summaries())
    post = get_object_or_404(posts, slug=slug)
    return related_posts(post, posts)[:limit]


@router.get(
    "/sitemap/", response=list[SitemapEntryOut], operation_id="blog_sitemap"
)
@decorate_view(only_params(*SCOPE_FILTERS), cacheable)
def sitemap(request, filters: Query[ScopeFilter]):
    """Every matching post's slug and last publication, unpaginated."""
    return filters.filter(live_posts()).values(
        "slug", updated_at=Coalesce("last_published_at", "publish_date")
    )


@router.get(
    "/categories/{slug}/",
    response=TermDetailOut,
    operation_id="blog_category",
)
@decorate_view(only_params(), cacheable)
def get_category(request, slug: str):
    return get_object_or_404(Category, slug=slug)


@router.get(
    "/groups/{slug}/", response=GroupDetailOut, operation_id="blog_group"
)
@decorate_view(only_params(), cacheable)
def get_group(request, slug: str):
    return get_object_or_404(Group.objects.select_related("parent"), slug=slug)


@router.get("/tags/{slug}/", response=TermDetailOut, operation_id="blog_tag")
@decorate_view(only_params(), cacheable)
def get_tag(request, slug: str):
    return get_object_or_404(Tag, slug=slug)


@router.get("/authors/{slug}/", response=AuthorOut, operation_id="blog_author")
@decorate_view(only_params(), cacheable)
def get_author(request, slug: str):
    return get_object_or_404(Author.objects.select_related("photo"), slug=slug)
