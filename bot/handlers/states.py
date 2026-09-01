from aiogram.fsm.state import State, StatesGroup


class InterviewStates(StatesGroup):
    waiting_position = State()
    awaiting_answer = State()
    awaiting_next = State()
    paywalled = State()


class SupportStates(StatesGroup):
    waiting_feedback = State()


class ResearchStates(StatesGroup):
    answering = State()
