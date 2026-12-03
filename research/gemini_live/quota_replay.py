"""Compared identical six-scene workloads after cooldown or serial synthetic prefill."""
import argparse
import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import random

from fixtures import fixtures
from lab import Trial, client_session, credential
from protocol import HERE, case_config


WORDS = ('orbit', 'stone', 'copper', 'map', 'river', 'lunar', 'leaf', 'noise', 'clock', 'optical', 'scale', 'light')


class Prefill(Trial):
    def __init__(self, client, key, words, seed):
        config = case_config('b-silent', 'probe')
        config.update(input='text', tools=False, context='uncompressed', episodes=1, scene_seconds=20)
        super().__init__('quota-prefill', config, client, key, {})
        rng = random.Random(seed)
        self.text = ('Reply with one word, ready. Ignore the following synthetic filler.\n' +
                     ' '.join(rng.choices(WORDS, k=words)))

    async def feed(self):
        sent = False
        while self.elapsed() < self.seconds:
            if not sent and self.observer.ready:
                sent = True
                await self.observer.request(self.text, episode=0, purpose='prefill')
            if any(row['kind'] == 'usage' for row in self.events):
                return
            if any(row.get('reason_category') == 'rate_or_quota' for row in self.events):
                return
            await asyncio.sleep(.05)


def save(output, name, raw):
    target = output / (name + '.json')
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(raw, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    temporary.replace(target)


async def run(args):
    args.output.mkdir(parents=True, exist_ok=True)
    key = credential(args.windows_credential)
    images = await asyncio.to_thread(fixtures)
    arms = (args.arm,) if args.arm else ('cooled', 'prefilled')
    order = [(pair, arm) for pair in range(1, args.pairs+1)
             for arm in arms if not (args.output / f'{arm}-{pair}.json').exists()]
    random.Random(args.seed).shuffle(order)
    save(args.output, f'plan-{args.seed}', {'order': order, 'cooldown_seconds': args.cooldown,
                                           'prefill_words': args.prefill_words, 'parallel_jobs': 1})
    async with client_session() as client:
        for pair, arm in order:
            print('cooldown', args.cooldown, 'before', arm, pair, flush=True)
            await asyncio.sleep(args.cooldown)
            prime = None
            if arm == 'prefilled':
                raw_prime = await Prefill(client, key, args.prefill_words, args.seed+pair).run()
                raw_prime.update(profile='quota-prefill', repetition=pair, seed=args.seed, parallel_jobs=1)
                save(args.output, f'prefill-{pair}', raw_prime)
                usage = [row for row in raw_prime['events'] if row['kind']=='usage' and 'promptTokenCount' in row['fields']]
                if usage:
                    row = usage[-1]
                    prime = {'started_utc': raw_prime['started_utc'], 'usage_ns': row['ns'],
                             'reported_input_tokens': row['fields']['promptTokenCount']}
                    print('prefill reported input tokens', pair, prime['reported_input_tokens'], flush=True)
                else:
                    print('no prefill usage sample', pair, flush=True)
                    if any(row.get('reason_category') == 'rate_or_quota' for row in raw_prime['events']):
                        print('provider rejected the prefill, cooling before the next arm', flush=True)
                        continue
            print('start identical workload', arm, pair, flush=True)
            raw = await Trial('b-silent', case_config('b-silent', 'probe'), client, key, images).run()
            if prime:
                elapsed = datetime.fromisoformat(raw['started_utc']) - datetime.fromisoformat(prime['started_utc'])
                prime['relative_to_workload_ns'] = round(elapsed.total_seconds()*-1e9) + prime['usage_ns']
            raw.update(profile='quota-pair', quota_arm=arm, prefill=prime, repetition=pair, seed=args.seed,
                       parallel_jobs=1, cooldown_seconds=args.cooldown)
            save(args.output, f'{arm}-{pair}', raw)
            print('saved', arm, pair, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pairs', type=int, choices=range(1, 4), default=1)
    parser.add_argument('--arm', choices=('cooled', 'prefilled'), help='Repeat one arm against an existing control')
    parser.add_argument('--cooldown', type=int, choices=range(65, 301), metavar='65–300', default=75)
    parser.add_argument('--prefill-words', type=int, choices=range(10_000, 45_001), metavar='10000–45000', default=42_000)
    parser.add_argument('--seed', type=int, default=1713)
    parser.add_argument('--windows-credential')
    parser.add_argument('--output', type=Path, default=HERE / 'results' / 'quota-pairs')
    options = parser.parse_args()
    if os.name == 'nt':
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
    asyncio.run(run(options))
