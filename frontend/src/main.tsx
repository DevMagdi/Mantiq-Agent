import i18n from "@/i18n";
import { setErrorTranslator } from "@/lib/api";
import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import "./i18n";
import { AuthProvider } from "./lib/session";
import { queryClient } from "./lib/query";
import { ToastProvider } from "./components/ui";
import "./styles/index.css";

// Errors raised anywhere in the app are answered in the language the reader is in.
setErrorTranslator((key, options) => i18n.t(key, options));

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AuthProvider>
          <ToastProvider>
            <App />
          </ToastProvider>
        </AuthProvider>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
