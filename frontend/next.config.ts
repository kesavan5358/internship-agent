import type { NextConfig } from "next";
import { backendUrl } from "./lib/api";

const apiProxyEnabled = process.env.ENABLE_API_PROXY === "1";

const config: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  devIndicators: false,
  // The browser cannot read ENABLE_API_PROXY itself; expose the resolved
  // build-time value so lib/api.ts can use relative paths through the rewrite.
  env: { NEXT_PUBLIC_API_PROXY: apiProxyEnabled ? "1" : "0" },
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
