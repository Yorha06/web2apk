package com.myexample.webtoapk;

import android.content.Context;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;

final class PublicSuffixList {
    private static volatile PublicSuffixList instance;

    private final Set<String> exact = new HashSet<>(12000);
    private final Set<String> wildcards = new HashSet<>(256);
    private final Set<String> exceptions = new HashSet<>(64);

    private PublicSuffixList() {}

    static PublicSuffixList get(Context ctx) {
        PublicSuffixList inst = instance;
        if (inst != null) return inst;
        synchronized (PublicSuffixList.class) {
            inst = instance;
            if (inst != null) return inst;
            inst = new PublicSuffixList();
            if (ctx != null) inst.load(ctx);
            instance = inst;
            return inst;
        }
    }

    private void load(Context ctx) {
        try (BufferedReader br = new BufferedReader(new InputStreamReader(
                ctx.getAssets().open("ublock/effective_tld_names.dat"), StandardCharsets.UTF_8))) {
            String line;
            while ((line = br.readLine()) != null) {
                line = line.trim();
                if (line.isEmpty() || line.startsWith("//")) continue;
                int sp = line.indexOf(' ');
                if (sp > 0) line = line.substring(0, sp);
                line = line.toLowerCase(Locale.US);
                if (line.startsWith("!")) exceptions.add(line.substring(1));
                else if (line.startsWith("*.")) wildcards.add(line.substring(2));
                else exact.add(line);
            }
        } catch (Exception ignored) {}
    }

    String registrableDomain(String host) {
        if (host == null || host.isEmpty()) return "";
        String h = host.toLowerCase(Locale.US);
        while (h.endsWith(".")) h = h.substring(0, h.length() - 1);
        if (h.isEmpty()) return "";
        if (h.indexOf(':') >= 0 || isIpv4(h)) return h;

        String[] labels = h.split("\\.");
        if (labels.length <= 1) return h;
        if (exact.isEmpty() && wildcards.isEmpty()) return fallbackSiteOf(labels);

        int suffixLabels = 1;
        for (int i = 0; i < labels.length; i++) {
            String cand = joinFrom(labels, i);
            if (exceptions.contains(cand)) {
                suffixLabels = Math.max(1, labels.length - i - 1);
                break;
            }
            if (exact.contains(cand)) {
                suffixLabels = Math.max(suffixLabels, labels.length - i);
                break;
            }
            if (i + 1 < labels.length && wildcards.contains(joinFrom(labels, i + 1))) {
                suffixLabels = Math.max(suffixLabels, labels.length - i);
                break;
            }
        }
        int regLabels = suffixLabels + 1;
        return labels.length <= regLabels ? h : joinFrom(labels, labels.length - regLabels);
    }

    boolean sameSite(String hostA, String hostB) {
        if (hostA == null || hostB == null) return false;
        String a = registrableDomain(hostA);
        String b = registrableDomain(hostB);
        return !a.isEmpty() && a.equals(b);
    }

    private static String joinFrom(String[] labels, int start) {
        StringBuilder sb = new StringBuilder();
        for (int i = start; i < labels.length; i++) {
            if (i > start) sb.append('.');
            sb.append(labels[i]);
        }
        return sb.toString();
    }

    private static boolean isIpv4(String s) {
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if ((c < '0' || c > '9') && c != '.') return false;
        }
        return true;
    }

    private static String fallbackSiteOf(String[] p) {
        if (p.length <= 2) return joinFrom(p, 0);
        String last = p[p.length - 1], second = p[p.length - 2];
        int keep = (last.length() == 2 && second.length() <= 3) ? 3 : 2;
        return p.length <= keep ? joinFrom(p, 0) : joinFrom(p, p.length - keep);
    }
}
