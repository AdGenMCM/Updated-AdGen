"""Classify provider errors without exposing raw responses or credentials."""
import logging

log = logging.getLogger(__name__)


def reconnect_message(platform):
    return f'Your {platform} authorization has expired or is no longer valid. Reconnect your account to continue.'


def provider_error(platform, exc):
    response = getattr(exc, 'response', None)
    status = getattr(response, 'status_code', None)
    try:
        payload = response.json() if response is not None else {}
    except (ValueError, TypeError):
        payload = {}
    # Google searchStream errors can arrive as a list containing an error envelope.
    if isinstance(payload, list):
        payload = next((item for item in payload if isinstance(item, dict) and 'error' in item), {})
    error = payload.get('error', {}) if isinstance(payload, dict) else {}
    error = error if isinstance(error, dict) else {}
    code = error.get('code')
    # Google REST errors can contain nested GoogleAdsFailure errorCode enums.
    details = error.get('details', [])
    enums = set()
    if isinstance(details, list):
        for detail in details:
            if not isinstance(detail, dict):
                continue
            for item in detail.get('errors', []) or []:
                if isinstance(item, dict) and isinstance(item.get('errorCode'), dict):
                    enums.update(str(v) for v in item['errorCode'].values())
    log.warning('%s API failure: HTTP %s, code %s, provider enums %s', platform, status, code, sorted(enums))
    if (platform == 'Meta Ads' and str(code) in {'190', '102'}) or status == 401 or error.get('status') == 'UNAUTHENTICATED' or enums.intersection({'OAUTH_TOKEN_EXPIRED','OAUTH_TOKEN_INVALID','OAUTH_TOKEN_REVOKED'}):
        return reconnect_message(platform)
    if enums.intersection({'REQUESTED_DATE_GRANULARITY_NOT_SUPPORTED', 'INVALID_VALUE_WITH_DURING_OPERATOR', 'INVALID_DATE'}):
        return f'{platform} could not retrieve the selected dates. Choose a more recent date range and try again.'
    if status == 429 or str(code) in {'4','17','32','613','80004'} and platform == 'Meta Ads' or error.get('status') == 'RESOURCE_EXHAUSTED' or enums.intersection({'RESOURCE_EXHAUSTED','RESOURCE_TEMPORARILY_EXHAUSTED'}):
        return f'{platform} is temporarily limiting requests. Wait a few minutes and try refreshing again.'
    if enums.intersection({'DEVELOPER_TOKEN_NOT_APPROVED','DEVELOPER_TOKEN_PROHIBITED','DEVELOPER_TOKEN_INVALID','DEVELOPER_TOKEN_REQUIRED','PROJECT_DISABLED','API_ACCESS_DENIED'}):
        return f'{platform} is temporarily unavailable. Please try again later or contact ADGen support.'
    if status == 403 or error.get('status') == 'PERMISSION_DENIED' or (platform == 'Meta Ads' and str(code) in {'10','200','294'}) or enums.intersection({'USER_PERMISSION_DENIED','CUSTOMER_NOT_ENABLED','CUSTOMER_NOT_FOUND'}):
        return f'Access to the selected {platform} account could not be verified. Check your account permissions or choose another account.'
    return f'We could not refresh {platform} data right now. Try again shortly. If the problem continues, contact ADGen support.'


def google_refresh_error(exc):
    # RefreshError may contain OAuth error JSON as a second argument.
    # Do not expose the exception text to the client.
    codes = {str(arg.get('error', '')) for arg in exc.args if isinstance(arg, dict)}
    if codes.intersection({'invalid_grant','invalid_token'}) or any('invalid_grant' in str(arg).lower() for arg in exc.args):
        return reconnect_message('Google Ads')
    return 'Google Ads authorization could not be refreshed right now. Please try again later or contact ADGen support.'
