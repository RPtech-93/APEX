import "./globals.css";
import Providers from "./providers";

export const metadata = {
  title: "Apex — RP Tech India",
  description: "AI-powered sales intelligence platform",
};

export const viewport = {
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({ children }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body>
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
