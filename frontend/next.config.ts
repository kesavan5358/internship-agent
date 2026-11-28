import type { NextConfig } from "next";
import { backendUrl } from "./lib/api";

const apiProxyEnabled = process.env.ENABLE_API_PROXY === "1";

const config: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  devIndicators: false,
  async rewrites() {
    if (!apiProxyEnabled) return [];
    return [
      {
        source: "/api/:path*",
        destination: `${backendUrl()}/api/:path*`,
      },
    ];
  },
};
export default config;
