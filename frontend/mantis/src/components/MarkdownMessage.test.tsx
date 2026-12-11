// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it } from "vitest";
import { MarkdownMessage } from "./MarkdownMessage";

describe("MarkdownMessage", () => {
  it("renders markdown headings, GFM lists, links, and code actions", async () => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <MarkdownMessage
          content={'# Answer\n\n- one\n- two\n\n[Docs](https://example.com)\n\n```python\nprint("hi")\n```'}
          onApplyCode={() => undefined}
          onInsertCode={() => undefined}
        />,
      );
    });

    expect(container.querySelector("h1")?.textContent).toBe("Answer");
    expect(container.querySelectorAll("li")).toHaveLength(2);
    expect(container.querySelector('a[href="https://example.com"]')).not.toBeNull();
    expect(container.querySelector(".markdown-code-card")).not.toBeNull();
    expect(container.textContent).toContain("Apply");
    expect(container.textContent).toContain("Insert");

    root.unmount();
    container.remove();
  });
});
