import { describe, expect, it } from "vitest";
import { assistantIntentLabel } from "./assistantIntent";

describe("assistant intent labels", () => {
  it("maps router decisions to visible assistant states", () => {
    expect(assistantIntentLabel("question")).toBe("Answering");
    expect(assistantIntentLabel("multi_step_task")).toBe("Planning");
    expect(assistantIntentLabel("small_edit")).toBe("Editing");
    expect(assistantIntentLabel("ambiguous")).toBe("Clarifying");
  });
});
