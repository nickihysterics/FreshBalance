from apps.core.models import ActionLog
from apps.staff.access import get_role_label


def log_action(action_type, description, *, actor=None, target=None, metadata=None):
    actor_name = ""
    actor_role = ""
    actor_object = None

    if actor is not None and getattr(actor, "is_authenticated", False):
        actor_object = actor
        actor_name = actor.get_full_name().strip() or actor.get_username()
        actor_role = get_role_label(actor)

    target_type = ""
    target_id = None
    target_repr = ""
    if target is not None:
        target_type = getattr(target._meta, "verbose_name", target.__class__.__name__)
        target_id = getattr(target, "pk", None)
        target_repr = str(target)

    return ActionLog.objects.create(
        actor=actor_object,
        actor_name=actor_name,
        actor_role=actor_role,
        action_type=action_type,
        target_type=str(target_type),
        target_id=target_id,
        target_repr=target_repr[:255],
        description=description,
        metadata=metadata or {},
    )
