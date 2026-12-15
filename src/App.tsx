/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

export default function App() {
  return (
    <main className="min-h-screen bg-[#0B1220] text-[#F1F5F9] flex items-center justify-center p-8">
      <div className="max-w-lg text-center space-y-4">
        <h1 className="text-3xl font-bold tracking-tight">
          Resume<span className="text-[#B6FF3B]">Radar</span>
        </h1>
        <p className="text-sm text-[#94A3B8]">
          ResumeRadar serves self-contained HTML templates from <code>resumeradar/templates/</code> via Flask (<code>resumeradar/app.py</code>) and the live preview server (<code>server.ts</code>).
        </p>
      </div>
    </main>
  );
}
