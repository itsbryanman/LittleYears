from django import template

from core.models import Child

register = template.Library()


@register.inclusion_tag("core/child_quick_switch.html", takes_context=True)
def child_quick_switch(context, current_child, target_url):
    from family.scope import visible_children

    request = context.get("request")
    user = getattr(request, "user", None)
    children = (
        visible_children(user) if user is not None else Child.objects.all()
    ).exclude(slug=current_child.slug)

    return {
        "children": children,
        "current_child": current_child,
        "target_url": target_url,
    }
