"""Sanitized provider diagnostics and a local 60-second usage proxy."""
from collections import deque
import re


WINDOW_NS = 60_000_000_000
STATUSES = frozenset(('RESOURCE_EXHAUSTED', 'UNAVAILABLE', 'INTERNAL', 'DEADLINE_EXCEEDED',
                      'INVALID_ARGUMENT', 'FAILED_PRECONDITION', 'PERMISSION_DENIED', 'UNAUTHENTICATED',
                      'NOT_FOUND', 'ABORTED', 'CANCELLED', 'UNKNOWN', 'OUT_OF_RANGE', 'UNIMPLEMENTED'))
ERROR_TEXT = re.compile(r'https?://\S+|[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}|'
                        r'\b(?:projects|organizations)/[^\s,;)]+|\b\d{9,}\b|[\w/+=.-]{25,}')


def safe_message(value, secret=None):
    if not isinstance(value, str) or not value:
        return None
    if secret:
        value = value.replace(secret, '[redacted]')
    return ' '.join(ERROR_TEXT.sub('[redacted]', value[:4096]).split())[:600]


def reason_category(message, status=None, code=None):
    text = message.casefold() if isinstance(message, str) else ''
    if status == 'RESOURCE_EXHAUSTED' or code == 429 or any(word in text for word in (
            'resource_exhausted', 'resource exhausted', 'quota', 'rate limit', 'too many requests',
            'tokens per minute', 'throttl')):
        return 'rate_or_quota'
    if any(word in text for word in ('too much load', 'overload', 'capacity', 'service limits')):
        return 'capacity_or_unspecified_limit'
    for category, words in (
        ('session_concurrency', ('concurrent', 'simultaneous sessions', 'active sessions')),
        ('inactivity', ('inactivity', 'idle timeout', 'no activity')),
        ('session_expiry', ('session duration', 'session time limit', 'session has expired')),
        ('policy_or_auth', ('policy', 'permission denied', 'unauthenticated', 'api key')),
        ('internal', ('internal error', 'internal server error', 'internal problem')),
    ):
        if any(word in text for word in words):
            return category
    return 'other' if text else None


def provider_diagnostics(error, secret=None, http_status=None):
    if not isinstance(error, dict):
        error = {}
    status = error.get('status')
    status = status if isinstance(status, str) and status in STATUSES else None
    code = error.get('code')
    code = code if type(code) is int else None
    message = error.get('message')
    details = error.get('details')
    details = details if isinstance(details, list) else []
    quota_failure = any(isinstance(item, dict) and item.get('@type') == 'type.googleapis.com/google.rpc.QuotaFailure'
                        for item in details)
    retry_delay = next((item.get('retryDelay') for item in details if isinstance(item, dict) and
                        item.get('@type') == 'type.googleapis.com/google.rpc.RetryInfo'), None)
    if not isinstance(retry_delay, str) or not re.fullmatch(r'\d{1,5}(?:\.\d{1,9})?s', retry_delay):
        retry_delay = None
    return {'status': status, 'provider_code': code, 'reason_message': safe_message(message, secret),
            'reason_category': 'rate_or_quota' if quota_failure else reason_category(message, status, http_status or code),
            'quota_failure_detail': quota_failure, 'retry_delay': retry_delay}


def rolling_prompt_proxy(events):
    """Sum last reported input count per local turn in (t-60s,t].

    Turns lacking usage do not enter the sum. History can recur in successive
    counts. The arrival time of metadata is only a proxy for quota debit time.
    """
    latest = {}
    for row in events:
        if row['kind'] == 'usage' and type(row['fields'].get('promptTokenCount')) is int:
            latest[row.get('socket'), row.get('generation')] = row
    observations = sorted(latest.values(), key=lambda row: row.get('wire_ns', row['ns']))
    recent = deque()
    total = 0
    estimated = []
    for row in sorted((*observations, *(row for row in events if row['kind'] != 'usage')),
                      key=lambda row: row.get('wire_ns', row['ns'])):
        at = row.get('wire_ns', row['ns'])
        while recent and at - recent[0][0] >= WINDOW_NS:
            total -= recent.popleft()[1]
        if row['kind'] == 'usage':
            count = row['fields']['promptTokenCount']
            recent.append((at, count))
            total += count
        if row['kind'] in ('usage', 'scene', 'assessment', 'stall', 'close', 'provider_error', 'setup_failed',
                           'connection_error', 'http_error', 'recovery'):
            estimated.append({'ns': at, 'kind': row['kind'], 'socket': row.get('socket'),
                              'generation': row.get('generation'), 'episode': row.get('episode'),
                              'input_proxy_60s': total, 'usage_samples_60s': len(recent)})
    return estimated
