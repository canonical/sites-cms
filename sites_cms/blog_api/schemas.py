from datetime import datetime

from ninja import Field, Schema

from blog_api.body import render_body


def absolute_url(request, url):
    # Unchanged when the storage already gives an absolute URL.
    return request.build_absolute_uri(url)


class TermOut(Schema):
    slug: str
    name: str


class TermDetailOut(TermOut):
    description: str


class GroupDetailOut(TermDetailOut):
    parent: str | None = Field(description="The parent group's slug")

    @staticmethod
    def resolve_parent(group):
        return group.parent.slug if group.parent else None


class ImageOut(Schema):
    """The original file. Websites choose their own sizes."""

    url: str
    width: int
    height: int
    alt: str

    @staticmethod
    def resolve_url(image, context):
        return absolute_url(context["request"], image.file.url)

    @staticmethod
    def resolve_alt(image):
        return image.description


class AuthorOut(Schema):
    slug: str
    name: str
    job_title: str
    bio: str
    photo: ImageOut | None


class PostOut(Schema):
    id: int
    slug: str
    title: str
    excerpt: str
    publish_date: datetime
    updated_at: datetime = Field(
        description="When the post was last published"
    )
    featured: bool
    author: AuthorOut | None
    featured_image: ImageOut | None
    categories: list[TermOut]
    groups: list[TermOut]
    tags: list[TermOut]
    body_html: str | None = Field(
        None,
        description="Only with include=body",
        exclude_if=lambda value: value is None,
    )

    @staticmethod
    def resolve_updated_at(post):
        return post.last_published_at or post.publish_date

    @staticmethod
    def resolve_categories(post):
        return post.categories.all()

    @staticmethod
    def resolve_groups(post):
        return [link.group for link in post.group_links.all()]

    @staticmethod
    def resolve_tags(post):
        return [link.tag for link in post.tag_links.all()]

    @staticmethod
    def resolve_body_html(post, context):
        request = context["request"]
        # Ninja has already checked `include` against the operation.
        if request.GET.get("include") != "body":
            return None
        return render_body(post, request)


class PostDetailOut(PostOut):
    body_html: str
    seo_title: str
    search_description: str

    @staticmethod
    def resolve_body_html(post, context):
        return render_body(post, context["request"])


class SitemapEntryOut(Schema):
    slug: str
    updated_at: datetime
