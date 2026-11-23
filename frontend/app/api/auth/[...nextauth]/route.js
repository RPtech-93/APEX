import NextAuth from "next-auth";
import CredentialsProvider from "next-auth/providers/credentials";

const BACKEND = process.env.BACKEND_URL || "http://localhost:8005";

export const authOptions = {
  providers: [
    CredentialsProvider({
      name: "credentials",
      credentials: {
        email: { label: "Email", type: "email" },
        password: { label: "Password", type: "password" },
      },
      async authorize(credentials) {
        try {
          const authCtrl = new AbortController();
          const authTimer = setTimeout(() => authCtrl.abort(), 15000);
          const res = await fetch(`${BACKEND}/auth/verify-password`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              email: credentials.email,
              password: credentials.password,
            }),
            signal: authCtrl.signal,
          });
          clearTimeout(authTimer);
          const data = await res.json();
          if (!data.success) throw new Error(data.message || "Invalid email or password.");

          // Fetch employee profile from RP Tech API via Flask
          let profileData = {};
          try {
            const profileRes = await fetch(`${BACKEND}/auth/employee-profile`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ email: data.email }),
            });
            const profile = await profileRes.json();
            if (profile.success) {
              profileData = {
                userid: profile.userid,
                username: profile.username,
                sapid: profile.sapid,
                company: profile.company,
                products: profile.products || [],
                branches: profile.branches || [],
                mgrcodes: profile.mgrcodes || [],
              };
            }
          } catch (profileErr) {
            console.error("[NextAuth] profile fetch error:", profileErr);
          }

          return {
            id: data.email,
            email: data.email,
            name: data.name || data.email.split("@")[0],
            role: data.role || "employee",
            brands: data.brands || [],
            designation: data.designation || "",
            ...profileData,
          };
        } catch (err) {
          console.error("[NextAuth] authorize error:", err);
          throw err;
        }
      },
    }),
  ],
  session: { strategy: "jwt", maxAge: 60 * 60 * 24 },
  pages: { signIn: "/" },
  callbacks: {
    async jwt({ token, user }) {
      if (user) {
        token.email       = user.email;
        token.name        = user.name;
        token.role        = user.role;
        token.brands      = user.brands;
        token.designation = user.designation;
        token.userid      = user.userid;
        token.username    = user.username;
        token.sapid       = user.sapid;
        token.company     = user.company;
        token.products    = user.products;
        token.branches    = user.branches;
        token.mgrcodes    = user.mgrcodes;
      }
      return token;
    },
    async session({ session, token }) {
      session.user.email       = token.email;
      session.user.name        = token.name;
      session.user.role        = token.role        || "employee";
      session.user.brands      = token.brands      || [];
      session.user.designation = token.designation || "";
      session.user.userid      = token.userid      || "";
      session.user.username    = token.username    || "";
      session.user.sapid       = token.sapid       || "";
      session.user.company     = token.company     || "";
      session.user.products    = token.products    || [];
      session.user.branches    = token.branches    || [];
      session.user.mgrcodes    = token.mgrcodes    || [];
      return session;
    },
  },
  secret: process.env.NEXTAUTH_SECRET || "apex-secret-key-change-in-production",
};

const handler = NextAuth(authOptions);
export { handler as GET, handler as POST };
