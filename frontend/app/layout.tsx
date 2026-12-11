import "./globals.css";
import Shell from "@/components/Shell";
import { I18nProvider } from "@/lib/i18n";

export const metadata = { title: "Qivara Factory" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ru">
      <body>
        <I18nProvider><Shell>{children}</Shell></I18nProvider>
      </body>
    </html>
  );
}
