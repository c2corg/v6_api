import binascii
import datetime
import hashlib
import logging
import os
import re
from enum import Enum

import bcrypt
from sqlalchemy import Boolean, Column, DateTime, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import backref, contains_eager, relationship
from sqlalchemy.sql.functions import func
from sqlalchemy.sql.schema import ForeignKey, Index

from c2corg_api.models import Base, enums, schema, users_schema
from c2corg_api.models.user_profile import UserProfile
from c2corg_api.models.utils import ArrayOfEnum

log = logging.getLogger(__name__)


class AccountNotValidated(Exception):
    def __init__(self):
        Exception.__init__(self, 'Account not validated yet')


# bcrypt only uses the first 72 bytes of a password. bcrypt < 5 silently
# ignored the rest, bcrypt >= 5 raises a ValueError instead. Truncating
# ourselves keeps every existing hash valid and long passwords working.
BCRYPT_MAX_PASSWORD_BYTES = 72


# the hash checked when no account has the name (see check_without_account)
_UNUSED_HASH = None


class PasswordUtil:
    """Utility class abstracting low-level password primitives."""

    @staticmethod
    def _bcrypt_input(password):
        if isinstance(password, str):
            password = password.encode('utf-8')
        return password[:BCRYPT_MAX_PASSWORD_BYTES]

    @staticmethod
    def encrypt_password(plain_password):
        return bcrypt.hashpw(
            PasswordUtil._bcrypt_input(plain_password), bcrypt.gensalt()
        ).decode('utf-8')

    @staticmethod
    def check_without_account(plain):
        """Check a password against a hash no password matches: the time of a check."""
        # the hash has the cost of the ones of the accounts (bcrypt's default)
        global _UNUSED_HASH
        if _UNUSED_HASH is None:
            _UNUSED_HASH = PasswordUtil.encrypt_password(os.urandom(32).hex())
        PasswordUtil.is_password_valid(plain, _UNUSED_HASH)
        return False

    @staticmethod
    def is_password_valid(plain, encrypted):
        if isinstance(encrypted, str):
            encrypted = encrypted.encode('utf-8')
        # checkpw compares in constant time
        try:
            return bcrypt.checkpw(PasswordUtil._bcrypt_input(plain), encrypted)
        except ValueError:
            # a stored value that is not a bcrypt hash ("Invalid salt", #592):
            # no password matches it, the user can ask for a new one
            log.warning('The stored password is not a bcrypt hash')
            return False


class Purpose(Enum):
    registration = 'regemail'
    new_password = 'newpass'  # nosec B105 - nonce prefix, not a password
    change_email = 'chgemail'


# a code as sent in the links of the emails: its purpose and 32 random bytes
NONCE_FORMAT = re.compile(r'(?:regemail|newpass|chgemail)_[0-9a-f]{64}')


def hash_nonce(nonce):
    """Return the stored form of a code: its purpose and its SHA-256."""
    # the purpose stays readable (purpose checks, purge of the accounts never
    # validated); `_sha256_` tells it from the codes stored in clear before
    purpose = nonce.partition('_')[0]
    digest = hashlib.sha256(nonce.encode('ascii')).hexdigest()
    return f'{purpose}_sha256_{digest}'


class User(Base):
    """Class containing the users' private and authentication data."""

    __tablename__ = 'user'
    __table_args__ = {'schema': users_schema}

    # the user id is the same as the document id of the user profile
    id = Column(
        Integer, ForeignKey(schema + '.user_profiles.document_id'), primary_key=True
    )
    profile = relationship(
        UserProfile,
        primaryjoin=id == UserProfile.document_id,
        uselist=False,
        backref=backref('user', uselist=False),
    )

    username = Column(String(200), nullable=False, unique=True)
    name = Column(String(200), nullable=False)
    forum_username = Column(String(25), nullable=False, unique=True)
    email = Column(String(200), nullable=False, unique=True)
    email_validated = Column(Boolean, nullable=False, default=False, index=True)
    email_to_validate = Column(String(200), nullable=True)
    moderator = Column(Boolean, nullable=False, default=False)
    validation_nonce = Column(String(200), nullable=True, unique=True)
    validation_nonce_expire = Column(
        DateTime(timezone=True), nullable=True, unique=False
    )
    _password = Column('password', String(255), nullable=False)
    last_modified = Column(
        DateTime(timezone=True),
        default=func.now(),
        onupdate=func.now(),
        nullable=False,
        index=True,
    )
    blocked = Column(Boolean, nullable=False, default=False)
    tos_validated = Column(DateTime(timezone=True), nullable=True, unique=False)

    lang = Column(
        String(2), ForeignKey(schema + '.langs.lang'), nullable=False, default='fr'
    )

    is_profile_public = Column(
        Boolean, nullable=False, default=False, server_default='FALSE'
    )

    # the feed on the homepage for a user is filtered on these activities
    feed_filter_activities = Column(
        ArrayOfEnum(enums.activity_type), nullable=False, server_default='{}'
    )

    # the feed on the homepage for a user is filtered on these langs
    feed_filter_langs = Column(
        ArrayOfEnum(enums.lang), nullable=False, server_default='{}'
    )

    # only show updates from followed users in the homepage feed
    feed_followed_only = Column(Boolean, server_default='FALSE', nullable=False)

    # what the UI keeps for the user on all their devices (e.g. the banners
    # they closed): {key: {"v": value, "t": when the server stored it}}, see
    # views.user_ui_preferences; replaced, never changed in place (JSONB
    # changes made in place are not seen)
    ui_preferences = Column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )

    ratelimit_remaining = Column(Integer)
    ratelimit_reset = Column(DateTime(timezone=True))
    ratelimit_last_blocked_window = Column(DateTime(timezone=True))
    ratelimit_times = Column(Integer, nullable=False, default=0)

    robot = Column(Boolean, nullable=False, default=False)

    def update_validation_nonce(self, purpose, days):
        """Generate and overwrite the nonce, and return it."""
        # A nonce is a random number which is used for authentication when
        # doing particular actions like changing password or validating an
        # email. It must have a short lifespan to avoid unused nonces to become
        # a security risk. Only its hash is stored: whoever reads the database
        # cannot use it; the returned nonce goes in the link of the email.
        if purpose != Purpose.registration and not self.email_validated:
            # An account must be validated before any other action is tried.
            raise AccountNotValidated()

        now = datetime.datetime.now(datetime.UTC)
        nonce = purpose.value + '_' + binascii.hexlify(os.urandom(32)).decode('ascii')
        self.validation_nonce = hash_nonce(nonce)
        self.validation_nonce_expire = now + datetime.timedelta(days=days)
        return nonce

    def validate_nonce_purpose(self, expected_purpose):
        nonce = self.validation_nonce
        prefix = expected_purpose.value + '_'
        return nonce is not None and nonce.startswith(prefix)

    def clear_validation_nonce(self):
        self.validation_nonce = None
        self.validation_nonce_expire = None

    def _get_password(self):
        return self._password

    def _set_password(self, password):
        self._password = PasswordUtil.encrypt_password(password)

    def validate_password(self, plain_password):
        """Check the password against existing credentials."""
        return PasswordUtil.is_password_valid(plain_password, self._password)

    password = property(_get_password, _set_password)


Index(
    'ix_users_user_lower_forum_username', func.lower(User.forum_username), unique=True
)


# the queries of the profiles (the views, the search index): here, not in the
# views, for the processes without them (the syncer)
def add_load_for_profiles(document_query, clazz):
    if clazz == UserProfile:
        # for profiles load names together from the associated user
        document_query = add_profile_filter(document_query, clazz).options(
            contains_eager(UserProfile.user).load_only(
                User.id, User.name, User.forum_username
            )
        )
    return document_query


def add_profile_filter(document_query, clazz):
    if clazz == UserProfile:
        # make sure only confirmed accounts are returned
        document_query = document_query.join(User).filter(User.email_validated)
    return document_query
