"""What happens to a song when it isn't certain which recording is meant, or that a file is
the right one: trawlerr's pick is taken (fetch), it waits for an answer (review), or it's
left out (skip). A playlist can have its own say, then its subscription, then the listener,
then the config."""

UNSURE = ("likely", "doubtful", "name only")
ACTIONS = ("fetch", "review", "skip")
CHOICES = ("fetch", "scheduled", "review")  # a listener's. scheduled: fetch where nobody is watching


def _subscription(cfg, user, source):
    return next((s for s in cfg.subscriptions if s.source == source and (s.user or user) == user), None)


def _usual(cfg, state, user, key, source):
    """The action for a playlist that has no say of its own; None: as [import] has each."""
    sub = _subscription(cfg, user, source)
    if sub and sub.unsure:
        return sub.unsure
    scheduled = bool(sub or (state.radio(user, key) or {}).get("every"))
    choice = state.unsure_choice(user)
    if choice == "scheduled":
        return "fetch" if scheduled else "review"
    return choice or (cfg.import_.scheduled if scheduled else "") or None


def policy(cfg, state, user, key, source=None, *, own=True):
    """{confidence: action} for a playlist. user: a name; key: the playlist's source_key;
    source: what it's made from, if a subscription makes it. own=False: without its own say."""
    mine = (state.playlist_for(user, key) or {}).get("unsure") if own else None
    action = mine or _usual(cfg, state, user, key, source)
    return cfg.import_.policy() | (dict.fromkeys(UNSURE, action) if action else {})


def word(policy_):
    """One action for all the unsure ones, or "mixed"."""
    actions = {policy_[c] for c in UNSURE}
    return actions.pop() if len(actions) == 1 else "mixed"
