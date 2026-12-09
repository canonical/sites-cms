from datetime import UTC, date, datetime, time

from django.db.models import Count, Exists, OuterRef, Prefetch, Q
from django.utils import timezone
from ninja import Field, FilterSchema

from blog.models import BlogPage, BlogPageGroup, BlogPageTag


def live_posts():
    """Live posts with no view restriction, newest first."""
    return (
        BlogPage.objects.live()
        .public()
        # Hidden at expiry, without waiting for publish_scheduled to run.
        .exclude(expire_at__lte=timezone.now())
        .order_by("-publish_date", "-pk")
    )


def post_summaries():
    """Live posts, with what a summary needs in a fixed few queries."""
    return (
        live_posts()
        .select_related("author__photo", "featured_image")
        .prefetch_related(
            "categories",
            Prefetch(
                "group_links",
                queryset=BlogPageGroup.objects.select_related("group"),
            ),
            Prefetch(
                "tag_links",
                queryset=BlogPageTag.objects.select_related("tag"),
            ),
        )
    )


def has_category(slugs):
    return Exists(
        BlogPage.categories.through.objects.filter(
            blogpage=OuterRef("pk"), category__slug__in=slugs
        )
    )


def has_term(link_model, term_field, slugs):
    return Exists(
        link_model.objects.filter(
            page=OuterRef("pk"), **{f"{term_field}__slug__in": slugs}
        )
    )


def start_of_day(day):
    return datetime.combine(day, time.min, tzinfo=UTC)


class ScopeFilter(FilterSchema):
    """Term filters that define a website's slice of the blog.

    A repeated filter matches any of its values. Filters combine with AND.
    A slug that does not exist matches nothing, so excluding by it has no
    effect.
    """

    category: list[str] | None = Field(None, description="Category slugs")
    tag: list[str] | None = Field(None, description="Tag slugs")
    group: list[str] | None = Field(None, description="Group slugs")
    tag_exclude: list[str] | None = Field(
        None, description="Leave out posts with any of these tag slugs"
    )

    def custom_expression(self):
        q = Q()
        if self.category:
            q &= Q(has_category(self.category))
        if self.tag:
            q &= Q(has_term(BlogPageTag, "tag", self.tag))
        if self.group:
            q &= Q(has_term(BlogPageGroup, "group", self.group))
        if self.tag_exclude:
            q &= ~Q(has_term(BlogPageTag, "tag", self.tag_exclude))
        return q


class PostFilter(ScopeFilter):
    """Scope filters plus listing-only filters."""

    author: str | None = Field(None, description="Author slug")
    featured: bool | None = None
    exclude: list[int] | None = Field(
        None, description="Leave out these post IDs"
    )
    after: date | None = Field(
        None, description="Published on or after this UTC date"
    )
    before: date | None = Field(
        None, description="Published before this UTC date"
    )

    def custom_expression(self):
        q = super().custom_expression()
        if self.author:
            q &= Q(author__slug=self.author)
        if self.featured is not None:
            q &= Q(featured=self.featured)
        if self.exclude:
            q &= ~Q(pk__in=self.exclude)
        if self.after:
            q &= Q(publish_date__gte=start_of_day(self.after))
        if self.before:
            q &= Q(publish_date__lt=start_of_day(self.before))
        return q


def related_posts(post, posts):
    """Other posts from `posts`, ranked by tags shared with `post`."""
    # Not post.tag_links: in a subquery, modelcluster's manager drops the
    # page filter and matches every tag.
    tag_ids = BlogPageTag.objects.filter(page=post).values("tag")
    return (
        posts.exclude(pk=post.pk)
        .filter(tag_links__tag__in=tag_ids)
        .annotate(shared_tags=Count("tag_links"))
        .order_by("-shared_tags", "-publish_date", "-pk")
    )
