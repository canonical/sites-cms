from django.dispatch import receiver
from wagtail.signals import page_published

from blog.models import BlogPage
from blog_api.body import make_renditions


@receiver(page_published, sender=BlogPage)
def make_published_renditions(sender, instance, **kwargs):
    # So that reading the post through the API never has to write.
    make_renditions(instance)
