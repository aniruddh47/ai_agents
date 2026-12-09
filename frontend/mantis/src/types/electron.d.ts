export {};

declare global {
  interface Window {
    mantis?: {
      selectWorkspace: () => Promise<string | null>;
      newWindow: () => Promise<void>;
      platform: () => Promise<string>;
      sessionToken: () => Promise<string | null>;
      setTitle: (title: string) => void;
    };
  }
}
