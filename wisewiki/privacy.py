"""wisewiki.privacy: Private topics: what may never leave the machine."""

from .util import VaultService


def is_private(cfg, meta):
    """A page is private if marked `private: true` or tagged with one of cfg['private_topics']."""
    priv = {str(t).lower() for t in cfg.get("private_topics") or []}
    return str(meta.get("private", "")).lower() in ("true", "yes", "1") or \
        any(str(t).lower() in priv for t in (meta.get("topics") or [])) or \
        (meta.get("type") == "topic" and str(meta.get("topic", "")).lower() in priv)


class Privacy(VaultService):
    """What stays on this machine: private topics and the public index.

    Get one with vault.privacy; the module-level functions below do the same for code written before the package."""

    def private_titles(self, cfg):
        vault = self.vault
        return {pg["title"] for pg in vault.page_meta_all() if is_private(cfg, pg["meta"])}

    def public_index_text(self, cfg, limit=9000):
        """index.md without lines about private pages — what a cloud model is allowed to see."""
        vault = self.vault
        hidden = self.private_titles(cfg)
        text = vault.index_text(limit=10 ** 9)
        if hidden:
            text = "\n".join(l for l in text.splitlines()
                             if not any(f"[[{t}]]" in l for t in hidden))
        return text[:limit]


# ── function API: each call builds the service and runs the method ──

def private_titles(vault, *args, **kwargs):
    """See Privacy.private_titles. (Same as Privacy(vault).private_titles.)"""
    return Privacy(vault).private_titles(*args, **kwargs)


def public_index_text(vault, *args, **kwargs):
    """index.md without lines about private pages — what a cloud model is allowed to see. (Same as Privacy(vault).public_index_text.)"""
    return Privacy(vault).public_index_text(*args, **kwargs)
