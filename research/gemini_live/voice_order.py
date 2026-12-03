"""Isolate tool speech ordering with exactly one explicit input per socket."""
import argparse
import asyncio
import json
from pathlib import Path
import random

import aiohttp

from lab import Trial, credential
from protocol import case_config


class SingleRequest(Trial):
    async def feed(self):
        self.event('scene', episode=0, expected='ON_TASK', planned_ns=0)
        while not self.observer.ready and self.elapsed() < 8:
            await asyncio.sleep(.05)
        if self.observer.ready:
            voice = self.queue_voice('manual', 0)
            self.voices[voice]['dispatched'] = True
            await self.send_assessment(0, 0, voice)
        await asyncio.sleep(max(0, self.seconds - self.elapsed()))


async def run(args):
    choices = {'single-blocking': ('BLOCKING', None),
               'single-default': ('NON_BLOCKING', None),
               'single-when-idle': ('NON_BLOCKING', 'WHEN_IDLE')}
    args.output.mkdir(parents=True, exist_ok=True)
    plan = [(label, rep) for rep in range(1, 4) for label in choices]
    random.Random(413).shuffle(plan)
    key = credential(args.windows_credential)
    async with aiohttp.ClientSession(trust_env=False) as client:
        for start in range(0, len(plan), 3):
            async def collect(label, rep):
                behavior, scheduling = choices[label]
                config = {**case_config('g-blocking', 'probe'), 'input': 'text', 'correlation': 'request',
                          'behavior': behavior, 'scheduling': scheduling, 'episodes': 1, 'scene_seconds': 20}
                raw = await SingleRequest(label, config, client, key, {}).run()
                raw.update(repetition=rep, profile='single-request', parallel_jobs=3)
                (args.output/f'{label}-{rep}.json').write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
                print('saved', label, rep, flush=True)

            await asyncio.gather(*(collect(label, rep) for label, rep in plan[start:start+3]))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--windows-credential')
    parser.add_argument('--output', type=Path, required=True)
    asyncio.run(run(parser.parse_args()))
