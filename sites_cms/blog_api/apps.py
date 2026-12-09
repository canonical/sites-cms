from django.apps import AppConfig


class BlogApiConfig(AppConfig):
    name = "blog_api"
    verbose_name = "Blog API"

    def ready(self):
        # Joins Wagtail's v3 API the way Wagtail's own apps add theirs.
        from wagtail.api.v3.api import api

        from blog_api import signals  # noqa: F401
        from blog_api.router import router

        api.add_router("/blog/", router)
