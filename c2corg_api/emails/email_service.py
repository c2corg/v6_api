import logging
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from functools import cache

from c2corg_api.config import asbool
from c2corg_api.models.common.attributes import default_langs

log = logging.getLogger(__name__)


@cache
def _get_file_content(lang, key):
    filepath = os.path.dirname(__file__) + f'/i18n/{lang}/{key}'
    if not os.path.isfile(filepath):
        filepath = os.path.dirname(__file__) + '/i18n/{}/{}'.format('fr', key)
    with open(filepath) as f:
        content = f.read().rstrip()  # No trailing new line in subject!
    return content


class EmailLocalizator:
    def __init__(self):
        self.default_lang = 'fr'

    def get_translation(self, lang, key):
        if lang not in default_langs:
            raise Exception('Bad language' + lang)
        try:
            return _get_file_content(lang, key)
        except Exception:
            log.exception(f'The {lang} translation for {key} could not be read')
            return _get_file_content('fr', key)


def masked_address(address):
    """Return an address that its owner recognizes, not readable by others."""
    local, _, domain = address.partition('@')
    return f'{local[:1]}***@{domain}'


# See https://docs.python.org/3/library/smtplib.html#smtplib.SMTP.sendmail
# https://github.com/Pylons/pyramid_mailer
# http://docs.pylonsproject.org/projects/pyramid/en/latest/narr/i18n.html
class EmailService:
    instance = None

    def __init__(self, settings):
        self.mail_from = settings['mail.from']
        host = settings['mail.host']
        port = settings['mail.port']
        self.mail_server = f'{host}:{port}'
        self.settings = settings
        localizator = EmailLocalizator()
        self._ = lambda lang, key: localizator.get_translation(lang, key)

    def _send_email(self, to_address, subject=None, body=None):
        log.debug(f'Sending email to {to_address} through {self.mail_server}')

        msg = MIMEMultipart()
        msg['From'] = self.mail_from
        msg['To'] = to_address
        msg['Subject'] = subject
        msg.attach(MIMEText(body, 'plain', 'utf-8'))

        if asbool(self.settings.get('mail.ssl', False)):
            smtp = smtplib.SMTP_SSL(
                self.settings['mail.host'], port=self.settings['mail.port']
            )
        else:
            smtp = smtplib.SMTP(
                self.settings['mail.host'], port=self.settings['mail.port']
            )

        if self.settings.get('mail.username', '') not in ('', 'None'):
            smtp.login(self.settings['mail.username'], self.settings['mail.password'])

        if asbool(self.settings.get('mail.tls', False)):
            smtp.starttls()

        smtp.sendmail(self.mail_from, to_address, msg.as_string())
        smtp.close()

    def send_registration_confirmation(self, user, link):
        self._send_email(
            user.email,
            subject=self._(user.lang, 'registration_subject'),
            body=self._(user.lang, 'registration_body') % link,
        )

    def send_request_change_password(self, user, link):
        body = self._(user.lang, 'password_change_body') % (link, user.username)
        self._send_email(
            user.email, subject=self._(user.lang, 'password_change_subject'), body=body
        )

    def send_change_email_confirmation(self, user, link):
        self._send_email(
            user.email_to_validate,
            subject=self._(user.lang, 'email_change_subject'),
            body=self._(user.lang, 'email_change_body') % link,
        )

    def _account_notice(self, user, key, values):
        # to the address of the account, with the page to ask for a new
        # password: whoever did not make the change takes the account back
        values = {
            'username': user.username,
            'link': '{}/auth'.format(self.settings['ui.url']),
            **values,
        }
        self._send_email(
            user.email,
            subject=self._(user.lang, f'{key}_subject'),
            body=self._(user.lang, f'{key}_body') % values,
        )

    def send_password_changed(self, user):
        """Tell the user that the password of the account changed."""
        self._account_notice(user, 'password_changed', {})

    def send_email_change_requested(self, user):
        """Tell the current address that another one was asked for."""
        self._account_notice(
            user,
            'email_change_requested',
            {'address': masked_address(user.email_to_validate)},
        )

    def send_rate_limiting_alert(self, user):
        url = '{}/profiles/{}'.format(self.settings['ui.url'], user.id)
        if user.blocked:
            body = self._('fr', 'rate_limiting_blocked_alert_body') % (user.name, url)
        else:
            body = self._('fr', 'rate_limiting_alert_body') % (
                user.name,
                url,
                user.ratelimit_times,
            )
        self._send_email(
            self.settings['rate_limiting.alert_address'],
            subject=self._('fr', 'rate_limiting_alert_subject'),
            body=body,
        )

    def send_account_removal(self, address, lang, key, values):
        """Tell a user about the removal of an account (`key`: its template)."""
        # key: account_<anonymization|merge>_<planned|done>; values: the
        # %(name)s of its body
        self._send_email(
            address,
            subject=self._(lang, f'{key}_subject'),
            body=self._(lang, f'{key}_body') % values,
        )

    def send_participant(
        self, address, lang, template, values, watching=False, **ids
    ):
        """Tell a user that someone added them to an outing or an xreport."""
        # template: outing_participant or xreport_participant; values: the
        # %(name)s of the templates; watching: they now watch its comments (a
        # line about it); ids: for the logs of the job
        comments = ''
        if watching:
            comments = '\n\n' + self._(lang, f'{template}_comments')
        values = {**values, 'comments': comments}
        self._send_email(
            address,
            subject=self._(lang, f'{template}_subject') % values,
            body=self._(lang, f'{template}_body') % values,
        )


def get_email_service(request):
    return get_email_service_from_settings(request.registry.settings)


def get_email_service_from_settings(settings):
    """Return the email service, for the scripts and jobs without a request."""
    if not EmailService.instance:
        EmailService.instance = EmailService(settings)
    return EmailService.instance
