import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // No other site may show these pages in a frame: clicks meant for that site could then steer a run.
  headers: async () => [
    {
      source: "/:path*",
      headers: [
        { key: "X-Frame-Options", value: "DENY" },
        { key: "X-Content-Type-Options", value: "nosniff" },
      ],
    },
  ],
  cacheComponents: true,
  partialPrefetching: true,
  experimental: {
    // The cache kept between builds gave outdated CSS (2026-12-30): a build right after an edit lacked it, the next one had it.
    turbopackFileSystemCacheForBuild: false,
  },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
