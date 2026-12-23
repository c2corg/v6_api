"""The suggestions of internal links (see c2corg_api.linksuggest).

Missing, duplicate or wrong ones.

The job (jobs.link_suggestions) keeps the suggestions of the collaborative
texts up to date; the moderators apply or dismiss them, and each decision is
kept: the feedback (a pair dismissed is not suggested again, a name often
dismissed goes down to `check` or is set aside) and the measures of the
quality of each rule. See docs/link-suggestions.md.
"""

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql.functions import func
from sqlalchemy.sql.schema import Column, ForeignKey, Index, UniqueConstraint
from sqlalchemy.sql.sqltypes import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    Integer,
    String,
    Text,
)

from c2corg_api.models import Base, schema, users_schema

# what becomes of a suggestion: applied as suggested, applied after a change
# (another target, other words), dismissed by a moderator, linked by a
# contributor (the job sees the link written), written by the bot (later)
APPLIED = 'applied'
CORRECTED = 'corrected'
DISMISSED = 'dismissed'
LINKED_BY_CONTRIBUTOR = 'linked_by_contributor'
AUTOMATIC = 'automatic'
OUTCOMES = (APPLIED, CORRECTED, DISMISSED, LINKED_BY_CONTRIBUTOR, AUTOMATIC)

# why a moderator dismissed one (optional)
REASONS = ('wrong_target', 'not_a_name', 'not_useful')

# the runs of the job
FULL = 'full'
INCREMENTAL = 'incremental'


def _document_id(**kwargs):
    return Column(
        Integer,
        ForeignKey(schema + '.documents.document_id', ondelete='CASCADE'),
        **kwargs,
    )


def _now(**kwargs):
    return Column(
        DateTime(timezone=True),
        default=func.now(),
        server_default=func.now(),
        nullable=False,
        **kwargs,
    )


class LinkSuggestion(Base):
    """An open suggestion: a link to add, remove or retarget in a locale."""

    # One per locale, action and target. Replaced by the job when the locale,
    # or a target near it, changes: the ids change then.

    __tablename__ = 'link_suggestions'

    id = Column(Integer, primary_key=True)

    document_id = _document_id(nullable=False)
    lang = Column(String(2), nullable=False)
    # the version of the locale analysed: an apply checks the text did not
    # change since
    locale_version = Column(Integer, nullable=False)

    # add, remove or retarget (linksuggest.analyse)
    action = Column(String(10), nullable=False)

    # where: the field of the locale, the offsets of the name (add) or of the
    # link (remove, retarget) in its text, the words as written
    field = Column(String(30), nullable=False)
    start_pos = Column(Integer, nullable=False)
    end_pos = Column(Integer, nullable=False)
    matched = Column(String(250), nullable=False)
    # the folded name (linksuggest.names.name_key): the feedback per name
    key = Column(String(250), nullable=False)

    # the document to link (add, retarget), or linked twice (remove)
    target_id = _document_id(nullable=False)
    # retarget: the document the link points to now
    current_target_id = _document_id()

    # the group whose quality is measured (assoc_full, near_route_title,
    # generic_parking, duplicate...) and its level: high or check
    rule = Column(String(30), nullable=False)
    level = Column(String(10), nullable=False)

    # why, shown to the moderators
    associated = Column(Boolean, nullable=False, default=False)
    distance_km = Column(Float)
    capitalized = Column(Boolean, nullable=False, default=False)

    # add: the other mentions of the name, where the link may be moved;
    # remove: the links to remove. [[field, start, end], ...]
    mentions = Column(JSONB, nullable=False, default=list, server_default='[]')

    created_at = _now()

    __table_args__ = (
        UniqueConstraint(
            'document_id',
            'lang',
            'action',
            'target_id',
            name='uq_link_suggestions_locale_action_target',
        ),
        Index(
            'ix_guidebook_link_suggestions_level_document_id', 'level', 'document_id'
        ),
        Index('ix_guidebook_link_suggestions_target_id', 'target_id'),
        Index('ix_guidebook_link_suggestions_key', 'key'),
        {'schema': schema},
    )


class LinkSuggestionDecision(Base):
    """What became of a suggestion: kept for good, the feedback and the measures."""

    __tablename__ = 'link_suggestion_decisions'

    id = Column(Integer, primary_key=True)

    # the suggestion as it was shown
    document_id = _document_id(nullable=False)
    lang = Column(String(2), nullable=False)
    action = Column(String(10), nullable=False)
    target_id = _document_id(nullable=False)
    current_target_id = _document_id()
    key = Column(String(250), nullable=False)
    rule = Column(String(30), nullable=False)
    level = Column(String(10), nullable=False)
    matched = Column(String(250), nullable=False)
    excerpt = Column(String(300))

    # see OUTCOMES; corrected: the document linked instead (null: the same,
    # other words); dismissed: why (REASONS, optional)
    outcome = Column(String(30), nullable=False)
    corrected_target_id = _document_id()
    reason = Column(String(30))

    # null for the outcomes the job sees (linked by a contributor)
    user_id = Column(
        Integer, ForeignKey(users_schema + '.user.id', ondelete='SET NULL')
    )
    decided_at = _now()
    # the version written by an apply (documents_versions.id)
    version_id = Column(Integer)
    # the link written was removed from the text afterwards (the job sees
    # the pair unlinked again): a negative signal, not suggested again
    reverted_at = Column(DateTime(timezone=True))
    # what a moderator's decision needs to be undone: the suggestion as it
    # was (field, start, end, associated, distance_km, capitalized, mentions,
    # locale_version), and an apply's link written ('link': [field, words])
    restore = Column(JSONB)

    __table_args__ = (
        # a pair dismissed is never suggested again
        Index(
            'ix_guidebook_link_suggestion_decisions_dismissed',
            'document_id',
            'lang',
            'action',
            'target_id',
            unique=True,
            postgresql_where=text(f"outcome = '{DISMISSED}'"),
        ),
        Index(
            'ix_guidebook_link_suggestion_decisions_pair', 'document_id', 'target_id'
        ),
        Index('ix_guidebook_link_suggestion_decisions_key', 'key'),
        Index(
            'ix_guidebook_link_suggestion_decisions_rule_decided_at',
            'rule',
            'decided_at',
        ),
        {'schema': schema},
    )


class LinkSuggestionLocale(Base):
    """A locale analysed, and its version then.

    The job analyses again the edited ones.
    """

    __tablename__ = 'link_suggestion_locales'

    document_id = _document_id(primary_key=True)
    lang = Column(String(2), primary_key=True)
    version = Column(Integer, nullable=False)
    analysed_at = _now()

    __table_args__ = ({'schema': schema},)


class LinkSuggestionTarget(Base):
    """A waypoint or route indexed, and what the index knew of it (a hash)."""

    # signature: a hash of its type, waypoint type, titles, prefixes and
    # place (rounded): a change makes the job analyse again the texts around

    __tablename__ = 'link_suggestion_targets'

    document_id = _document_id(primary_key=True)
    signature = Column(BigInteger, nullable=False)

    __table_args__ = ({'schema': schema},)


class LinkSuggestionCapRate(Base):
    """How often a name is written capitalized in all the texts (the full run)."""

    __tablename__ = 'link_suggestion_cap_rates'

    key = Column(String(250), primary_key=True)
    capitalized = Column(Integer, nullable=False)
    total = Column(Integer, nullable=False)

    __table_args__ = ({'schema': schema},)


class LinkSuggestionKeyOverride(Base):
    """A name a moderator set aside (block), lowered (check) or put back (allow)."""

    __tablename__ = 'link_suggestion_key_overrides'

    key = Column(String(250), primary_key=True)
    action = Column(String(10), nullable=False)
    user_id = Column(
        Integer, ForeignKey(users_schema + '.user.id', ondelete='SET NULL')
    )
    set_at = _now()

    __table_args__ = ({'schema': schema},)


class LinkSuggestionKeyLevel(Base):
    """The level of a name as the feedback set it at the last run (block, check).

    A name whose level changes since is analysed again in the texts naming it.
    """

    __tablename__ = 'link_suggestion_key_levels'

    key = Column(String(250), primary_key=True)
    level = Column(String(10), nullable=False)

    __table_args__ = ({'schema': schema},)


class LinkSuggestionRun(Base):
    """A run of the job: what it did and what it cost (monitoring)."""

    __tablename__ = 'link_suggestion_runs'

    id = Column(Integer, primary_key=True)
    kind = Column(String(20), nullable=False)
    started_at = _now()
    duration = Column(Float)  # seconds
    cpu = Column(Float)  # seconds
    locales = Column(Integer)
    added = Column(Integer)
    removed = Column(Integer)
    error = Column(Text)
    # the version of the rules (RULES_VERSION) the run applied: a full run again
    # when it changes
    rules_version = Column(Integer)

    __table_args__ = (
        Index('ix_guidebook_link_suggestion_runs_started_at', 'started_at'),
        {'schema': schema},
    )
