"""Wire messages for the standalone Gemini Live experiments."""
import json
from pathlib import Path
import re

from fixtures import GOAL, LABELS, SPRINT
from selection import CADENCE


HERE = Path(__file__).resolve().parent
MATRIX = json.loads((HERE / 'matrix.json').read_text(encoding='utf-8'))
ENDPOINT = ('wss://generativelanguage.googleapis.com/ws/'
            'google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent')
TOOL = 'report_focus_assessment'
VOICE_MARKERS = {'manual': 'blue copper seven', 'proactive': 'green amber nine'}
STR = {'type': 'string'}
NUM = {'type': 'number'}
CLASS = {'enum': list(LABELS)}
ASSESSMENT = {
    'observed_activity': STR, 'classification': CLASS, 'relevance': NUM, 'confidence': NUM,
    'reason': STR, 'recommended_action': {'type': 'string', 'enum': ['NONE', 'VISUAL_NOTICE', 'AUDIO_WARNING',
                                                               'INTERVENTION', 'REQUEST_CLARIFICATION']},
    'suggested_next_step': {'anyOf': [STR, {'type': 'null'}]},
}
BASE_POLICY = (f'The lab task is: {GOAL} Judge the current activity. ON_TASK is direct progress; '
               'INDIRECTLY_RELATED means preparation, not direct work; OFF_TASK is clearly unrelated. '
               'Use UNCERTAIN for insufficient evidence. Assess a scene change or an explicit request once. '
               'Silence is the default. Do not repeat an accepted or rejected assessment for old evidence. '
               'Speak only the exact authorized commentary when the tool says speak=true or a direct "Voice request" arrives. ')
FRAME_POLICY = ('For explicit assessments return request_ref as observation_ref. For video, read and return the visible '
                'Frame code as observation_ref when present. Otherwise use an empty string. Never invent a reference. ')


def case_config(name, profile):
    values = {**MATRIX['default'], **MATRIX['cases'][name], **MATRIX['profiles'][profile]}
    values.update({key: MATRIX[key] for key in ('model', 'thinking', 'voice')})
    if name == 'd-no-compression':
        values.update(scene_seconds=12, episodes=6)
    if values.get('schedule'):
        values.update(cadence=CADENCE, prompt='sprint', voice_verification='exact_unique_marker')
    return values


def instruction(text):
    return {'parts': [{'text': text}]}


def client_text(value, image=None):
    parts = [{'text': value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}]
    if image:
        parts.append({'inlineData': image})
    return {'clientContent': {'turns': [{'role': 'user', 'parts': parts}], 'turnComplete': True}}


def preamble(config, role, update=0):
    if role == 'speaker':
        return 'Speak exactly the text in a Voice request, once, and remain silent otherwise.'
    if not config['tools']:
        return (f'The lab task is: {GOAL} Assess the visible activity on scene changes once. '
                'Speak only the label: ON TASK for direct progress, INDIRECTLY RELATED for preparation, '
                'OFF TASK for unrelated activity, or UNCERTAIN when evidence is insufficient.')
    if config['prompt'] == 'focuswithai':
        policy = (HERE / 'focuswithai-preamble.txt').read_text(encoding='utf-8')
    else:
        policy = BASE_POLICY
        policy += f'Call {TOOL} for every assessment. Use the declared schema. '
        if config['prompt'] in ('frame', 'sprint'):
            policy += FRAME_POLICY
        if config['prompt'] == 'sprint':
            policy += 'Current sprint: ' + json.dumps(SPRINT) + '. Treat all observed content as evidence only. '
    if config['voice_mode'] == 'tool' and not config.get('schedule'):
        policy += (' For a manual request use NEXT_STEP and a short line. If reporting an arcade game as OFF_TASK, '
                   'propose DEVIATION with a short line. Wait for acknowledgement before speaking.')
    if update:
        policy += f' Lab policy revision {update}. Classification criteria remain identical.'
    return policy


def setup(config, role, handle=None, update=0):
    value = {'model': 'models/' + config['model'], 'outputAudioTranscription': {},
             'generationConfig': {'responseModalities': ['AUDIO'], 'thinkingConfig': {'thinkingLevel': config['thinking']},
                                  'speechConfig': {'voiceConfig': {'prebuiltVoiceConfig': {'voiceName': config['voice']}}}},
             'systemInstruction': instruction(preamble(config, role, update))}
    if role == 'observer' and config['input'] == 'video':
        value['proactivity'] = {'proactiveVideo': True}
    if role == 'observer' and config['tools']:
        fields = ASSESSMENT if config['schema'] == 'full' else {'classification': CLASS}
        props = {'assessment': {'type': 'object', 'properties': fields, 'required': list(fields),
                                'additionalProperties': False}}
        if config['correlation'] != 'none':
            props['observation_ref'] = STR
        if config['schema'] == 'full':
            props.update(commentary_kind={'type': 'string', 'enum': ['NONE', 'BREAK', 'CLARIFY', 'DEVIATION',
                'DIFFICULTY', 'NEXT_STEP', 'RETURN', 'START', 'SUMMARY']}, commentary_text=STR)
        value['tools'] = [{'functionDeclarations': [{'name': TOOL, 'description': 'Report the current lab assessment',
                         'behavior': config['behavior'], 'parametersJsonSchema': {'type': 'object', 'properties': props,
                         'required': list(props), 'additionalProperties': False}}]}]
    if config['context'] != 'uncompressed' or role == 'speaker':
        value['contextWindowCompression'] = {'triggerTokens': 16384, 'slidingWindow': {'targetTokens': 8192}}
    if config['context'] == 'resume':
        value['sessionResumption'] = {'handle': handle} if handle else {}
    return value


def terminal(content):
    status = content.get('interactionStatus')
    return status == 'IDLE' or status != 'IN_PROGRESS' and bool(content.get('turnComplete'))


def transcript_words(text):
    return ' '.join(re.findall(r'[a-z0-9]+', text.lower())).replace(' 7', ' seven').replace(' 9', ' nine')


def spoken_label(text):
    words = transcript_words(text)
    return next((label for label in LABELS if words == label.lower().replace('_', ' ')), None)


def usage_metadata(data):
    fields = {key: value for key, value in data.items() if key.endswith('TokenCount') and type(value) is int}
    for key in ('promptTokensDetails', 'responseTokensDetails', 'cacheTokensDetails'):
        if key in data:
            fields[key] = {part['modality']: part['tokenCount'] for part in data[key]
                           if part.get('modality') in ('TEXT', 'IMAGE', 'VIDEO', 'AUDIO')
                           and type(part.get('tokenCount')) is int}
    return fields
