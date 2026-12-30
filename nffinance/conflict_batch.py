"""Prepare explicit conflict choices and submit using the existing per-day API."""

def prepare(groups, choices):
    rows = [(g['date'], i) for g in groups for i in g['items']]
    if len(rows) != len(choices) or any(c not in ('vault', 'nff', 'skip') for c in choices):
        raise ValueError('请选择全部冲突项目')
    result = {}
    for (day, item), source in zip(rows, choices):
        result.setdefault(day, []).append({k: item[k] for k in ('channel', 'vault_cents', 'nff_cents')} | {'source': source})
    return result


def submit(batch, resolve, acknowledged):
    """Stop on first failure; never retry an uncertain remote write automatically."""
    completed = []
    for day, items in batch.items():
        try:
            result = resolve(day, items)
            if result.get('ok') is not True or result.get('date') != day:
                raise RuntimeError('服务器未明确确认提交')
            acknowledged(day, result)
            completed.append(day)
        except Exception as exc:
            return completed, day, str(exc)
    return completed, None, ''
