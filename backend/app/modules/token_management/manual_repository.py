from sqlalchemy import and_, func, select

from .models import ManualRevision as Manual


class ManualRepository:
    def __init__(self, db):
        self.db = db

    def latest(self, topics, *, full=False):
        latest = (select(Manual.slug, func.max(Manual.version).label("version"))
                  .where(Manual.audience.in_(topics)).group_by(Manual.slug).subquery())
        cols = [Manual.slug, Manual.title, Manual.version, Manual.audience, Manual.updated_at]
        if full:
            cols.append(Manual.body)
        return self.db.execute(select(*cols).join(
            latest, and_(Manual.slug == latest.c.slug, Manual.version == latest.c.version)
        ).order_by(Manual.slug)).all()

    def get(self, slug, *, topics=None, version=None):
        q = select(Manual).where(Manual.slug == slug)
        if version is not None:
            q = q.where(Manual.version == version)
        if topics is not None:
            q = q.where(Manual.audience.in_(topics))
        return self.db.scalar(q.order_by(Manual.version.desc()).limit(1))

    def history(self, slug):
        return self.db.execute(select(Manual.version, Manual.updated_at)
                               .where(Manual.slug == slug).order_by(Manual.version.desc())).all()

    def append(self, slug, title, audience, body, *, version=1, editor=None):
        self.db.add(Manual(slug=slug, title=title, audience=audience, body=body,
                           version=version, editor_id=editor))
