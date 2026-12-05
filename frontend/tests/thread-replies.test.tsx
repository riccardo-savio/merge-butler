import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ThreadReplies } from "@/components/thread-replies";

import { thread } from "./factories";

const noop = async () => undefined;

function editor(): HTMLTextAreaElement {
  return screen.getByRole("textbox") as HTMLTextAreaElement;
}

describe("ThreadReplies editing", () => {
  it("starts every edit from the current draft", () => {
    const { rerender } = render(
      <ThreadReplies jobId={1} threads={[thread()]} pushed={false} onChange={noop} />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Modifica" }));
    fireEvent.change(editor(), { target: { value: "testo scartato" } });
    fireEvent.click(screen.getByRole("button", { name: "Annulla" }));
    fireEvent.click(screen.getByRole("button", { name: "Modifica" }));
    expect(editor().value).toBe("Fatto, grazie.");

    fireEvent.click(screen.getByRole("button", { name: "Annulla" }));
    rerender(
      <ThreadReplies
        jobId={1}
        threads={[thread({ reply_markdown: "Bozza aggiornata" })]}
        pushed={false}
        onChange={noop}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Modifica" }));
    expect(editor().value).toBe("Bozza aggiornata");
  });

  it("keeps a code change reply unpublishable until the push", () => {
    render(
      <ThreadReplies
        jobId={1}
        threads={[thread({ thread_class: "code_change" })]}
        pushed={false}
        onChange={noop}
      />,
    );
    const publish = screen.getByRole("button", { name: "Pubblica" }) as HTMLButtonElement;
    expect(publish.disabled).toBe(true);
    expect(screen.getByText("bozza")).toBeTruthy();
  });
});
