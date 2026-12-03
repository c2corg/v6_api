from base64 import b64encode
from unittest.mock import ANY, patch

import pytest

from c2corg_api.emails.email_service import EmailLocalizator
from c2corg_api.models.common.attributes import default_langs
from c2corg_api.models.user import User


@patch('c2corg_api.emails.email_service.smtplib.SMTP')
def test_send_email(smtp, settings, email_service):
    email_service._send_email('toto@localhost', subject='s', body='b')

    smtp.assert_called_once_with(settings['mail.host'], port=settings['mail.port'])

    smtp.return_value.sendmail.assert_called_once_with(
        settings['mail.from'], 'toto@localhost', ANY
    )

    msg = smtp.return_value.sendmail.call_args_list[0][0][2]
    assert 'From: noreply@camptocamp.org' in msg
    assert 'To: toto@localhost' in msg
    assert 'Subject: s' in msg
    assert 'Content-Type: text/plain; charset="utf-8"' in msg
    assert 'Content-Transfer-Encoding: base64' in msg
    assert b64encode(b'b').decode('utf8') in msg


@patch('c2corg_api.emails.email_service.EmailService._send_email')
def test_registration_confirmation(_send_email, email_service):
    user = User(email='me@localhost', lang='en')
    link = 'http://somelink'
    email_service.send_registration_confirmation(user, link)

    _send_email.assert_called_once_with(
        'me@localhost',
        subject='Registration on Camptocamp.org',
        body="""Hello

To activate your account click on http://somelink

Thank you very much
The Camptocamp.org team""",
    )


@patch('c2corg_api.emails.email_service.EmailService._send_email')
def test_masked_new_address(_send_email, email_service):
    user = User(
        username='me', email='me@localhost', email_to_validate='newme@example.org'
    )
    user.lang = 'en'
    email_service.send_email_change_requested(user)

    (to,) = _send_email.call_args.args
    assert to == 'me@localhost'
    assert 'n***@example.org' in _send_email.call_args.kwargs['body']


def test_localization():
    localizator = EmailLocalizator()
    for key in ['registration', 'password_change']:
        for lang in default_langs:
            subject = localizator.get_translation(lang, key + '_subject')
            body = localizator.get_translation(lang, key + '_body')
            assert len(subject) > 0
            assert len(body) > 0
            assert '%s' in body

    # the emails of the account removals: their values are named
    values = {'name': 'n', 'target': 't', 'date': '2026-12-01', 'forum': 'f'}
    for reason in ['anonymization', 'merge']:
        for stage in ['planned', 'done']:
            key = f'account_{reason}_{stage}'
            for lang in default_langs:
                subject = localizator.get_translation(lang, key + '_subject')
                body = localizator.get_translation(lang, key + '_body')
                text = body % values
                assert '\n' not in subject
                assert '%' not in text
                # the account named, between the quotes of the language
                assert any(q in text for q in ('"n"', '« n »', '»n«'))
                if reason == 'merge':
                    assert any(q in text for q in ('"t"', '« t »', '»t«'))
                if stage == 'planned':
                    assert '2026-12-01' in text
                    assert text.count(' f\n') == 1

    # the notices of the account changes
    values = {'username': 'u', 'link': 'L', 'address': 'a***@example.org'}
    for key in ['password_changed', 'email_change_requested']:
        for lang in default_langs:
            subject = localizator.get_translation(lang, key + '_subject')
            body = localizator.get_translation(lang, key + '_body')
            text = body % values
            assert '\n' not in subject
            assert '%' not in text
            assert any(q in text for q in ('"u"', '« u »', '»u«', '“u”', '「u」'))
            assert ' L' in text or 'L\n' in text or text.endswith('L')
            if key == 'email_change_requested':
                assert 'a***@example.org' in text

    def badlang():
        localizator.get_translation('toto', 'registration_subject')

    with pytest.raises(Exception):
        badlang()
