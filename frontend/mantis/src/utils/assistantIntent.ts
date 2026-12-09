export type AssistantIntent = "chat" | "question" | "small_edit" | "multi_step_task" | "ambiguous";

export function assistantIntentLabel(intent: AssistantIntent): string {
  if (intent === "multi_step_task") return "Planning";
  if (intent === "small_edit") return "Editing";
  if (intent === "question") return "Answering";
  if (intent === "ambiguous") return "Clarifying";
  return "Conversational";
}
