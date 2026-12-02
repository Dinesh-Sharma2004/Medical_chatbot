import { useState } from "react";

// Mounted once per authenticated account. Reloading the app releases every message.
export function useChatHistory() {
  const [activeChat, setActiveChat] = useState(null);
  function createNewChat(mode = "basic") {
    const chatId =
      crypto.randomUUID?.() ||
      Array.from(crypto.getRandomValues(new Uint32Array(4)), (n) =>
        n.toString(16),
      ).join("-");
    const now = Date.now();
    setActiveChat({
      chatId,
      mode,
      title: "New chat",
      messages: [],
      createdAt: now,
      updatedAt: now,
    });
    return chatId;
  }
  function saveChat(id, messages, mode, selection = {}) {
    setActiveChat((chat) =>
      chat?.chatId !== id
        ? chat
        : {
            ...chat,
            ...selection,
            mode,
            messages,
            updatedAt: Date.now(),
            title:
              chat.title === "New chat"
                ? messages
                    .find((m) => m.role === "user")
                    ?.content.slice(0, 48) || chat.title
                : chat.title,
          },
    );
  }
  return {
    activeChat,
    createNewChat,
    saveChat,
    clearAllChats: () => setActiveChat(null),
  };
}
