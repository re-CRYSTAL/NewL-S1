from aiogram import Router, F
from aiogram.types import CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from sqlalchemy import select
from services.database import AsyncSessionLocal, User, Quiz, Question, Answer
from services.quiz_service import QuizService
from services.localization import get_text
import asyncio
import logging
import random

logger = logging.getLogger(__name__)
router = Router()

class QuizTaking(StatesGroup):
    taking_quiz = State()
    answering_question = State()

@router.callback_query(F.data.startswith("quiz_"))
async def start_quiz(callback: CallbackQuery, state: FSMContext):
    """Start taking a quiz"""
    quiz_id = int(callback.data.split("_")[1])
    
    try:
        async with AsyncSessionLocal() as session:
            stmt = select(Quiz).where(Quiz.id == quiz_id)
            result = await session.execute(stmt)
            quiz = result.scalar_one_or_none()
            
            if not quiz:
                await callback.answer("❌ Quiz not found")
                return
            
            user_id = callback.from_user.id
            stmt = select(User).where(User.user_id == user_id)
            result = await session.execute(stmt)
            user = result.scalar_one_or_none()
            
            texts = get_text(user.language)
            
            # Prepare quiz data
            questions = quiz.questions
            if user.settings.shuffle_questions:
                questions = random.sample(questions, len(questions))
            
            await state.set_state(QuizTaking.taking_quiz)
            await state.update_data(
                quiz_id=quiz_id,
                user_id=user_id,
                questions=[q.id for q in questions],
                current_question_index=0,
                correct_answers=0,
                total_questions=len(questions),
                language=user.language
            )
            
            await show_question(callback, state, quiz, questions[0], user.language)
        
        await callback.answer()
    except Exception as e:
        logger.error(f"Error starting quiz: {e}")
        await callback.answer("❌ Error")

async def show_question(callback_or_msg, state: FSMContext, quiz: Quiz, question: Question, language: str):
    """Display question to user"""
    texts = get_text(language)
    data = await state.get_data()
    current_index = data.get("current_question_index", 0)
    total = data.get("total_questions", 1)
    
    # Get answers for question
    answers = question.answers
    if data.get("shuffle_answers"):
        answers = random.sample(answers, len(answers))
    
    # Build keyboard with answers
    buttons = []
    for i, answer in enumerate(answers):
        buttons.append([InlineKeyboardButton(
            text=f"{chr(65+i)}) {answer.text}",
            callback_data=f"answer_{answer.id}"
        )])
    
    buttons.append([InlineKeyboardButton(text="⏭️ " + texts["skip"], callback_data="skip_question")])
    keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)
    
    text = f"<b>{quiz.title}</b>\n\n"
    text += f"❓ <i>Question {current_index + 1}/{total}</i>\n\n"
    text += f"⏳ <b>60 sec</b>\n\n"
    text += f"{question.text}"
    
    if hasattr(callback_or_msg, 'message'):
        await callback_or_msg.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
    else:
        await callback_or_msg.answer(text, reply_markup=keyboard, parse_mode="HTML")
    
    # Start timer
    await state.update_data(question_start_time=asyncio.get_event_loop().time())

@router.callback_query(F.data.startswith("answer_"))
async def process_answer(callback: CallbackQuery, state: FSMContext):
    """Process user answer"""
    answer_id = int(callback.data.split("_")[1])
    data = await state.get_data()
    
    try:
        async with AsyncSessionLocal() as session:
            # Get answer and check if correct
            stmt = select(Answer).where(Answer.id == answer_id)
            result = await session.execute(stmt)
            answer = result.scalar_one_or_none()
            
            if answer and answer.is_correct:
                correct = True
                correct_answers = data.get("correct_answers", 0) + 1
            else:
                correct = False
                correct_answers = data.get("correct_answers", 0)
            
            await state.update_data(correct_answers=correct_answers)
            
            texts = get_text(data.get("language"))
            
            # Show result for this question
            result_text = "✅ Correct!" if correct else "❌ Wrong!"
            
            keyboard = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⏭️ " + texts["next"], callback_data="next_question")]
            ])
            
            await callback.message.edit_text(
                f"{result_text}\n\n{texts['correct_answer']}: {answer.question.answers[-1].text if not correct else answer.text}",
                reply_markup=keyboard,
                parse_mode="HTML"
            )
        
        await callback.answer()
    except Exception as e:
        logger.error(f"Error processing answer: {e}")
        await callback.answer("❌ Error")

@router.callback_query(F.data == "next_question")
async def show_next_question(callback: CallbackQuery, state: FSMContext):
    """Show next question"""
    data = await state.get_data()
    current_index = data.get("current_question_index", 0)
    total_questions = data.get("total_questions", 1)
    
    if current_index + 1 >= total_questions:
        # Quiz finished
        await finish_quiz(callback, state)
        return
    
    current_index += 1
    await state.update_data(current_question_index=current_index)
    
    try:
        async with AsyncSessionLocal() as session:
            questions = data.get("questions", [])
            if current_index < len(questions):
                question_id = questions[current_index]
                stmt = select(Question).where(Question.id == question_id)
                result = await session.execute(stmt)
                question = result.scalar_one_or_none()
                
                stmt = select(Quiz).where(Quiz.id == data.get("quiz_id"))
                result = await session.execute(stmt)
                quiz = result.scalar_one_or_none()
                
                await show_question(callback, state, quiz, question, data.get("language"))
            else:
                await finish_quiz(callback, state)
        
        await callback.answer()
    except Exception as e:
        logger.error(f"Error showing next question: {e}")
        await callback.answer("❌ Error")

async def finish_quiz(callback: CallbackQuery, state: FSMContext):
    """Finish quiz and show results"""
    data = await state.get_data()
    correct = data.get("correct_answers", 0)
    total = data.get("total_questions", 1)
    percentage = (correct / total * 100) if total > 0 else 0
    
    user_id = data.get("user_id")
    quiz_id = data.get("quiz_id")
    language = data.get("language")
    
    # Update statistics
    await QuizService.update_statistics(user_id, quiz_id, correct, total)
    
    texts = get_text(language)
    
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 " + texts["retry_quiz"], callback_data=f"quiz_{quiz_id}")],
        [InlineKeyboardButton(text="⬅️ " + texts["back"], callback_data="back_to_menu")]
    ])
    
    result_text = f"<b>🎯 {texts['quiz_finished']}</b>\n\n"
    result_text += f"📊 Score: <b>{correct}/{total}</b>\n"
    result_text += f"📈 Percentage: <b>{percentage:.0f}%</b>\n"
    
    if percentage >= 80:
        result_text += f"\n🌟 {texts['excellent']}"
    elif percentage >= 60:
        result_text += f"\n👍 {texts['good']}"
    else:
        result_text += f"\n📚 {texts['keep_trying']}"
    
    await callback.message.edit_text(
        result_text,
        reply_markup=keyboard,
        parse_mode="HTML"
    )
    
    await state.clear()

@router.callback_query(F.data == "skip_question")
async def skip_question(callback: CallbackQuery, state: FSMContext):
    """Skip current question"""
    await show_next_question(callback, state)