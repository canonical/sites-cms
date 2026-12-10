"""Decorators for the operations' Django views (Ninja's decorate_view)."""

from functools import wraps

from django.conf import settings
from django.utils.cache import (
    get_conditional_response,
    patch_cache_control,
    set_response_etag,
)
from wagtail.api.v3.errors import problem_response


def only_params(*allowed):
    """Reject query parameters the operation does not declare.

    Ninja ignores them, so a misspelt filter would silently match more.
    """

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            unknown = sorted(set(request.GET) - set(allowed))
            if unknown:
                return problem_response(
                    status=422,
                    detail="Validation failed",
                    errors=[
                        {
                            "type": "unknown_parameter",
                            "loc": ["query", name],
                            "msg": f"Unknown query parameter: {name}",
                        }
                        for name in unknown
                    ],
                )
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


def cacheable(view):
    """Let shared caches keep a success, and answer 304 when unchanged."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        if response.status_code != 200:
            return response
        patch_cache_control(
            response, public=True, max_age=settings.BLOG_API_CACHE_SECONDS
        )
        set_response_etag(response)
        return get_conditional_response(
            request, etag=response["ETag"], response=response
        )

    return wrapper
