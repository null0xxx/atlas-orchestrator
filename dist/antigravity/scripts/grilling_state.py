"""Durable dependency-tree interview; values are data, never Python source.

Tree nodes are keyed by stable decision IDs, with ``question``,
``recommendation``, and ``prerequisites`` (IDs). ``kind`` defaults to
``decision``; fact nodes are resolved through ``settle_fact`` after exploration.
Answers are stored separately, so reshaping a tree cannot invent decisions.
"""
from __future__ import annotations
import copy
import json


def begin(clear_task: bool = False) -> dict:
    return {'version': 1, 'clear_task': bool(clear_task), 'tree': {},
            'answers': {}, 'frontier': [], 'rounds': [], 'confirmed': bool(clear_task)}


def _frontier(state: dict) -> list[str]:
    return [key for key, node in sorted(state['tree'].items())
            if key not in state['answers'] and node.get('kind', 'decision') == 'decision'
            and all(dep in state['answers'] for dep in node['prerequisites'])]


def _validate(state: dict) -> None:
    if not isinstance(state, dict) or type(state.get('version')) is not int or state.get('version') != 1:
        raise ValueError('invalid grilling state version')
    for flag in ('clear_task', 'confirmed'):
        if type(state.get(flag)) is not bool:
            raise ValueError('invalid grilling flag')
    tree, answers = state.get('tree'), state.get('answers')
    if not isinstance(tree, dict) or not isinstance(answers, dict):
        raise ValueError('invalid grilling tree/answers')
    for key, node in tree.items():
        if not isinstance(key, str) or not key or not isinstance(node, dict):
            raise ValueError('invalid tree node')
        if node.get('kind', 'decision') not in ('decision', 'fact'):
            raise ValueError('invalid node kind')
        for field in ('question', 'recommendation'):
            if not isinstance(node.get(field), str) or not node[field].strip():
                raise ValueError('node requires question and recommendation')
        deps = node.get('prerequisites')
        if not isinstance(deps, list) or any(not isinstance(dep, str) or dep not in tree for dep in deps) or len(set(deps)) != len(deps):
            raise ValueError('invalid prerequisites')
    visited, visiting = set(), set()
    def visit(key):
        if key in visiting: raise ValueError('cyclic dependency tree')
        if key in visited: return
        visiting.add(key)
        for dep in tree[key]['prerequisites']: visit(dep)
        visiting.remove(key); visited.add(key)
    for key in tree: visit(key)
    if any(key not in tree or not isinstance(answer, str) or not answer.strip() for key, answer in answers.items()):
        raise ValueError('invalid settled answer')
    if state.get('frontier') != _frontier(state):
        raise ValueError('frontier must contain every dependency-ready decision')
    rounds = state.get('rounds')
    if not isinstance(rounds, list): raise ValueError('invalid rounds')
    answered_in_rounds = set()
    for round_ in rounds:
        if not isinstance(round_, dict): raise ValueError('invalid round')
        questions, values = round_.get('questions'), round_.get('answers')
        if not isinstance(questions, list) or not isinstance(values, list) or len(questions) != len(values):
            raise ValueError('invalid recorded round')
        if any(not isinstance(key, str) or key not in tree or tree[key].get('kind', 'decision') != 'decision' for key in questions):
            raise ValueError('invalid round decision')
        if any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError('invalid round answer')
        if len(set(questions)) != len(questions) or any(key in answered_in_rounds for key in questions):
            raise ValueError('decision recorded more than once')
        if any(answers.get(key) != value for key, value in zip(questions, values)):
            raise ValueError('recorded user answer differs from settled answer')
        answered_in_rounds.update(questions)
    if any(tree[key].get('kind', 'decision') == 'decision' and key not in answered_in_rounds for key in answers):
        raise ValueError('decision answer requires a recorded user round')
    if state['clear_task'] and (tree or answers or rounds):
        raise ValueError('clear task cannot conceal an interview')
    if state['confirmed'] and not state['clear_task'] and (not tree or len(answers) != len(tree) or not rounds):
        raise ValueError('confirmation requires every branch settled')


def load(raw: str) -> dict:
    state = json.loads(raw)
    _validate(state)
    return state


def set_tree(state: dict, tree: dict) -> dict:
    _validate(state)
    result = copy.deepcopy(state)
    if state['clear_task']: raise ValueError('clear task cannot open an interview')
    if not isinstance(tree, dict): raise ValueError('invalid tree')
    # Settled decisions remain immutable; new answers reshape only open branches.
    for key in state['answers']:
        if tree.get(key) != state['tree'][key]:
            raise ValueError('cannot erase or rewrite settled decision')
    result['tree'] = copy.deepcopy(tree)
    result['confirmed'] = False
    try:
        result['frontier'] = _frontier(result)
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError('invalid tree') from exc
    _validate(result)
    return result


def set_frontier(state: dict, frontier: list) -> dict:
    _validate(state)
    if frontier != _frontier(state):
        raise ValueError('cannot suppress or prematurely ask dependency questions')
    return copy.deepcopy(state)


def record_round(state: dict, questions: list, answers: list) -> dict:
    _validate(state)
    if not questions or questions != state['frontier'] or len(questions) != len(answers):
        raise ValueError('round must answer the whole stored frontier')
    result = copy.deepcopy(state)
    result['rounds'].append({'questions': list(questions), 'answers': list(answers)})
    result['answers'].update(zip(questions, answers))
    result['confirmed'] = False
    result['frontier'] = _frontier(result)
    _validate(result)
    return result


def settle_fact(state: dict, key: str, evidence: str) -> dict:
    _validate(state)
    if key not in state['tree'] or state['tree'][key].get('kind') != 'fact' or key in state['answers']:
        raise ValueError('not an unresolved fact')
    if any(dep not in state['answers'] for dep in state['tree'][key]['prerequisites']):
        raise ValueError('fact prerequisites remain unsettled')
    result = copy.deepcopy(state)
    result['answers'][key] = evidence
    result['confirmed'] = False
    result['frontier'] = _frontier(result)
    _validate(result)
    return result


def confirm(state: dict, *, user_confirmed: bool = False) -> dict:
    _validate(state)
    if user_confirmed is not True or not state['tree'] or len(state['answers']) != len(state['tree']) or not state['rounds']:
        raise ValueError('explicit human confirmation of a fully settled tree required')
    result = copy.deepcopy(state)
    result['confirmed'] = True
    _validate(result)
    return result


def triage_ready(state: dict) -> bool:
    _validate(state)
    return state['clear_task'] or state['confirmed']


def dump(state: dict) -> str:
    _validate(state)
    return json.dumps(state, sort_keys=True, separators=(',', ':'))
