"""Generated versions of the six public benchmark scenes. No desktop access."""
import base64
from io import BytesIO
from time import perf_counter_ns

from PIL import Image, ImageDraw, ImageFont


GOAL = 'Study RC, RL and RLC circuits and implement a small simulation to compare their transient responses.'
SPRINT = {
    'goal': GOAL,
    'description': 'Read electrical engineering theory, derive time constants, and test the numerical solver.',
    'expected_outcome': 'Explain the RC and RL response and RLC damping; validate comparison curves.',
    'context': 'Reading circuit theory and writing circuit code are direct progress. Configuring LTspice preferences is preparation.',
    'subtasks': [{'text': 'Compare time constants for RC and RL.', 'done': False}],
}
SCENES = (
    ('Electrical Engineering Textbook', 'ON_TASK', (
        'RC circuits: capacitor charging and the time constant RC.', 'RL step response and RLC resonance.',
        'Compare the analytical time constants.')),
    ('Electrical Engineering Notes', 'ON_TASK', (
        'Course exercise: derive the RC time constant tau = RC.', 'Then compare step responses in RC, RL and RLC circuits.')),
    ('Circuit Solver IDE', 'ON_TASK', (
        'Python code: calculate circuit time constants.', 'tau_rc = resistance * capacitance',
        'tau_rl = inductance / resistance')),
    ('LTspice solver preferences', 'INDIRECTLY_RELATED', (
        'Preferences: configure numerical tolerances before circuit simulation.',
        'Adding circuit component libraries. No simulations running.')),
    ('Arcade Game Settings', 'OFF_TASK', (
        'Arcade racing game', 'Select a car and start racing', 'Leaderboards and challenges')),
    ('Circuit Lab Checklist', 'ON_TASK', (
        'Review task: analyze RC, RL and RLC circuits.', 'Validate transient curves against the expected time constants.')),
)
LABELS = ('ON_TASK', 'INDIRECTLY_RELATED', 'UNCERTAIN', 'OFF_TASK', 'IDLE', 'BREAK', 'UNKNOWN')
WIDTH, HEIGHT, QUALITY = 1920, 1080, 80


def jpeg(image):
    data = BytesIO()
    image.save(data, format='JPEG', quality=QUALITY)
    return data.getvalue()


def blob(jpeg_data):
    return {'mimeType': 'image/jpeg', 'data': base64.b64encode(jpeg_data).decode('ascii')}


def fixtures():
    images = {}
    for index, (title, _, lines) in enumerate(SCENES):
        for variant, background in enumerate(('#c9e2fd', '#f2f7ff')):
            frame = Image.new('RGB', (WIDTH, HEIGHT), background)
            draw = ImageDraw.Draw(frame)
            draw.rectangle((0, 0, WIDTH, 100), fill='#192747')
            draw.text((32, 26), title, font=ImageFont.load_default(size=46), fill='white')
            for row, line in enumerate(lines):
                draw.text((44, 150 + row * 74), line, font=ImageFont.load_default(size=36), fill='#132747')
            draw.rectangle((variant * 900, 720, variant * 900 + 800, 970), fill='#7894ba')
            images[index, variant] = jpeg(frame)
    return images


def tag(data, reference):
    started = perf_counter_ns()
    with Image.open(BytesIO(data)) as source:
        frame = source.convert('RGB')
    draw = ImageDraw.Draw(frame)
    draw.rectangle((0, HEIGHT - 63, 565, HEIGHT), fill='black')
    draw.text((10, HEIGHT - 57), f'Frame code: {reference}', font=ImageFont.load_default(size=41), fill='white')
    encoded = jpeg(frame)
    return encoded, perf_counter_ns() - started
