"use client";

import { Suspense } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { ChatView } from "@/components/chat/chat-view";

/** The address holds the conversation, so a reload and the back button return to it. */
function ChatRoute() {
  const router = useRouter();
  const id = useSearchParams().get("c");
  return (
    <ChatView
      id={id}
      onOpen={(next, replace) => {
        const url = next ? `/chat?c=${next}` : "/chat";
        if (replace) window.history.replaceState(null, "", url);
        else router.push(url);
      }}
    />
  );
}

export default function ChatPage() {
  return (
    <Suspense>
      <ChatRoute />
    </Suspense>
  );
}
