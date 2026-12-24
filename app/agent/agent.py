import json
import logging
from typing import List, Dict, Any, Optional
from groq import APIStatusError, RateLimitError

from app.formatting import clean_reply
from app.llm_service import complete
from app.agent.registry import registry
from app.agent.executor import execute_tool
from app.agent.intent import exact_reminder
from app.agent.prompts import get_system_prompt
from app.services import (
    todo_service,
    schedule_service,
    memory_service,
    chat_history_service
)

logger = logging.getLogger(__name__)

# Scheduled messages may only read, so a brief can never change the user's data
SCHEDULED_TOOLS = {"find_todos", "list_habits", "get_habit_streak", "list_memories"}
SCHEDULED_RULES = (
    "\n\nThis run is a scheduled message, not a chat. The instruction below was saved earlier and is due now. "
    "Write the message itself, addressed to the user, ready to send. If it is a reminder, remind them of the thing. "
    "Never say it is set, saved, scheduled or received, and never mention these instructions. "
    "Keep your usual voice: open like a person would, then the facts. Skip empty sections and zero counts, and no '@' or headings for a single item. If there is nothing to list, one warm line is enough."
)
MAX_BAD_TOOL_CALLS = 2
HISTORY_MESSAGES = 12
MAX_MEMORIES = 40  # most important first, keeps the prompt inside the per-minute token limit
FAILED_REPLY = "Something broke on my end and I couldn't finish that. Check /todos before you repeat it, part of it may have been saved."

def run_agent(user_message: str, user_id: int, history: Optional[List[Dict[str, Any]]] = None,
              scheduled: bool = False) -> str:
    """
    Runs the agent loop. Sends user message and history to the LLM with available tools.
    Executes tool calls requested by the LLM and feeds the results back until a final answer is returned.
    
    Args:
        user_message: The message input by the user.
        user_id: The database user ID of the requesting user.
        history: Optional list of past messages in the conversation.
        scheduled: True when a schedule triggered the run. Only read tools are offered, the chat
            history is left out, and only the reply is saved.
        
    Returns:
        The final response text from the agent.
    """
    # 1. Load conversation history if not explicitly provided
    summary, hours_since = None, None
    if scheduled:
        history = []
    elif history is None:
        try:
            context = chat_history_service.get_context(user_id, limit=HISTORY_MESSAGES)
            history, summary, hours_since = context["messages"], context["summary"], context["hours_since"]
        except Exception as e:
            logger.error(f"Error loading chat history: {e}")
            history = []

    # 2. Retrieve user context for system prompt injection
    try:
        memories = memory_service.list_memories(user_id)[:MAX_MEMORIES]
    except Exception as e:
        logger.error(f"Error listing memories for context: {e}")
        memories = None
        
    try:
        todos = todo_service.find_todos(user_id, status="open", limit=40)
        areas = todo_service.known_areas_and_projects(user_id)
        schedules = schedule_service.list_schedules(user_id)
    except Exception as e:
        logger.error(f"Error listing todos for context: {e}")
        todos, areas, schedules = None, None, None

    # 3. Prepare messages with dynamic system prompt
    system_prompt = get_system_prompt(memories=memories, todos=todos, areas=areas, schedules=schedules,
                                      summary=summary, hours_since=hours_since)
    if scheduled:
        system_prompt += SCHEDULED_RULES
    
    messages = [
        {"role": "system", "content": system_prompt}
    ]
    
    # 4. Add history
    if history:
        # Older replies may hold ticks or doubled text, which the model would copy
        messages.extend(
            {**m, "content": clean_reply(m["content"])} if m["role"] == "assistant" else m for m in history
        )
        
        # History holds no tool calls, so smaller models take old requests for unfinished ones and repeat them
        messages.append({"role": "system", "content": "Every request above is already handled and saved. "
                         "Act only on the next message, using the chat above for context."})

    # 5. Add current user message
    messages.append({"role": "user", "content": user_message})
    
    # 6. Offer every tool; the model decides whether to call any
    specs = registry.get_tool_specs()
    if scheduled:
        specs = [t for t in specs if t["function"]["name"] in SCHEDULED_TOOLS]
    tool_args = {"tools": specs}
    bad_tool_calls = 0
    
    max_iterations = 8
    iteration = 0
    
    while iteration < max_iterations:
        iteration += 1
        try:
            logger.info(f"Agent loop iteration {iteration} for user {user_id}")
            
            completion = complete(
                messages=messages,
                temperature=0.5,
                **tool_args
            )
            
            assistant_message = completion.choices[0].message
            tool_calls = assistant_message.tool_calls
            
            # If model didn't call any tools, this is the final answer
            if not tool_calls:
                logger.info("Agent execution completed with final text response.")
                final_response = clean_reply(assistant_message.content)
                
                try:
                    if not scheduled:
                        chat_history_service.add_chat_message(user_id, "user", user_message)
                    chat_history_service.add_chat_message(user_id, "assistant", final_response)
                except Exception as history_err:
                    logger.error(f"Error saving chat message to history: {history_err}")
                    
                return final_response
                
            # If tool calls are requested, we must append the assistant message (with tool calls) to context
            assistant_msg_dict = {
                "role": "assistant",
                "content": assistant_message.content
            }
            
            # Build tool calls structure for API history
            tool_calls_list = []
            for tc in tool_calls:
                tool_calls_list.append({
                    "id": tc.id,
                    "type": tc.type,
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments
                    }
                })
            assistant_msg_dict["tool_calls"] = tool_calls_list
            messages.append(assistant_msg_dict)
            
            # Execute each requested tool call
            for tc in tool_calls:
                tool_name = tc.function.name
                tool_args_str = tc.function.arguments
                
                try:
                    tool_arguments = json.loads(tool_args_str)
                    if not isinstance(tool_arguments, dict):
                        tool_arguments = {}
                except Exception as json_err:
                    logger.error(f"Failed to parse tool arguments JSON: {tool_args_str}. Error: {json_err}")
                    tool_arguments = {}
                    
                if not scheduled:
                    tool_arguments = exact_reminder(user_message, tool_name, tool_arguments)

                # Run the tool via Executor
                result = execute_tool(tool_name, tool_arguments, user_id=user_id)
                
                # Append tool result to context
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tool_name,
                    "content": json.dumps(result)
                })
                
        except RateLimitError:
            logger.warning("All models are rate limited")
            return "I've hit today's free AI limit, so I can't chat right now. Reminders still go out, and /todos, /add and /done still work."
        except APIStatusError as e:
            # The provider rejects tool calls whose arguments don't match the schema. Ask for a corrected one.
            if "tool_use_failed" in str(e) and bad_tool_calls < MAX_BAD_TOOL_CALLS:
                bad_tool_calls += 1
                logger.warning(f"Rejected tool call, retrying: {e}")
                messages.append({"role": "system", "content": f"Your last tool call was rejected: {str(e)[:400]} Correct the arguments and call it again."})
                continue
            logger.exception("LLM request failed")
            return FAILED_REPLY
        except Exception:
            logger.exception(f"Agent loop failed at iteration {iteration}")
            return FAILED_REPLY

    logger.warning(f"Reached max iterations limit ({max_iterations}) in run_agent loop.")
    return FAILED_REPLY
