import type { Metadata, Viewport } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import { Toaster } from "sonner";
import { ThemeProvider } from "@/components/ThemeProvider";
import { AuthProvider } from "@/lib/AuthContext";
import { PwaManager } from "@/components/PwaManager";
import { PwaSplashScreen } from "@/components/PwaSplashScreen";
import "./globals.css";

const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

const SITE_URL = process.env.NEXT_PUBLIC_SITE_URL || "https://ai-career-opportunity-filter-agent.vercel.app";

export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  title: "AI Career Filter — Student Job & Exam Radar",
  description:
    "Zero-noise internships, direct ATS boards, official GATE / TCS NQT / PSU exam alerts & tailored AI prep.",
  applicationName: "AI Career Filter",
  icons: {
    icon: [
      { url: "/logo.svg", type: "image/svg+xml" },
      { url: "/icon-192.png", sizes: "192x192", type: "image/png" },
      { url: "/icon-512.png", sizes: "512x512", type: "image/png" },
    ],
    apple: [{ url: "/apple-touch-icon.png", sizes: "180x180", type: "image/png" }],
  },
  appleWebApp: {
    capable: true,
    statusBarStyle: "default",
    title: "AI Career",
  },
  openGraph: {
    type: "website",
    title: "AI Career Filter — Student Job & Exam Radar",
    description:
      "Personalized AI-scored internships, direct ATS boards, official GATE / TCS NQT / PSU exam alerts & tailored AI prep.",
    siteName: "AI Career Filter",
    images: [
      {
        url: "/og-image.png",
        width: 1200,
        height: 630,
        alt: "AI Career Filter — Student-First Career & Exam Radar",
      },
    ],
  },
  twitter: {
    card: "summary_large_image",
    title: "AI Career Filter — Student Job & Exam Radar",
    description:
      "Zero-noise internships, direct ATS boards, official GATE / TCS NQT / PSU exam alerts & tailored AI prep.",
    images: ["/og-image.png"],
  },
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#f8fafc" },
    { media: "(prefers-color-scheme: dark)", color: "#020617" },
  ],
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html
      lang="en"
      suppressHydrationWarning
      className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="min-h-full flex flex-col bg-slate-50 dark:bg-slate-950 text-slate-900 dark:text-slate-100">
        <ThemeProvider attribute="class" defaultTheme="system" enableSystem disableTransitionOnChange>
          <AuthProvider>
            <PwaSplashScreen />
            {children}
            <PwaManager />
            <Toaster position="bottom-right" richColors />
          </AuthProvider>
        </ThemeProvider>
      </body>
    </html>
  );
}
