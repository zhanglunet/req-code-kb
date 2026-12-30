package evrun;

import java.io.*;
import java.lang.reflect.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;

/** What the changed classes call. Lives in the bootstrap class loader, so it
 *  reaches Spring only by reflection. Writes one JSON file per process into
 *  $EV_OUT, in the form pack.py reads. */
public final class Ev {
    record Method(int file, String name, int args, String owner) {}
    record Site(String owner, String name, int args) {}
    record Edge(int file, int line, int caller, int callee, boolean direct) {}
    record Outside(int file, int line, int caller, int site) {}
    record Sql(String text, boolean fetched) {}

    static final List<String> files = new ArrayList<>();
    static final Map<String, Integer> fileIds = new HashMap<>();
    static final List<Method> methods = new ArrayList<>();
    static final Map<Integer, Integer> firsts = new ConcurrentHashMap<>();
    static final List<Site> sites = new ArrayList<>();
    static final Map<Site, Integer> siteIds = new HashMap<>();
    static final Set<List<Object>> declared = ConcurrentHashMap.newKeySet();
    static final Set<String> problems = ConcurrentHashMap.newKeySet();
    static volatile Method[] methodArray = new Method[0];
    static volatile Site[] siteArray = new Site[0];

    static final Set<Edge> edges = ConcurrentHashMap.newKeySet();
    static final Set<Outside> outside = ConcurrentHashMap.newKeySet();
    static final Set<List<Object>> routes = ConcurrentHashMap.newKeySet();
    static final Map<List<String>, Served> served = new ConcurrentHashMap<>();
    static final Served elsewhere = new Served();
    static final Set<Object> seenServlets = Collections.newSetFromMap(new IdentityHashMap<>());

    static final class Served {
        final Set<Sql> sql = ConcurrentHashMap.newKeySet();
        final Set<Long> lines = ConcurrentHashMap.newKeySet();
        void add(Served other) { sql.addAll(other.sql); lines.addAll(other.lines); }
    }

    /** One thread: the project's functions now running, and the request. */
    static final class Now {
        int[] method = new int[64], line = new int[64], file = new int[64], site = new int[64];
        int depth;
        int requests;
        Served request;
        List<String> route;
        boolean busy;
        Set<Long> known = new HashSet<>();      // lines already told, to be quick
    }
    static final ThreadLocal<Now> now = ThreadLocal.withInitial(Now::new);

    static { Runtime.getRuntime().addShutdownHook(new Thread(Ev::write)); }

    // --- while classes are loaded
    public static synchronized int file(String path) {
        return fileIds.computeIfAbsent(path, p -> { files.add(p); return files.size() - 1; });
    }
    public static synchronized int method(int file, String name, int args, String owner) {
        methods.add(new Method(file, name, args, owner));
        if (methods.size() > methodArray.length) methodArray = Arrays.copyOf(methods.toArray(new Method[0]), methods.size() * 2);
        else methodArray[methods.size() - 1] = methods.get(methods.size() - 1);
        return methods.size() - 1;
    }
    public static synchronized int site(String owner, String name, int args) {
        Site s = new Site(owner, name, args);
        Integer had = siteIds.get(s);
        if (had != null) return had;
        sites.add(s); siteIds.put(s, sites.size() - 1);
        if (sites.size() > siteArray.length) siteArray = Arrays.copyOf(sites.toArray(new Site[0]), sites.size() * 2);
        else siteArray[sites.size() - 1] = s;
        return sites.size() - 1;
    }
    public static void first(int method, int line) { firsts.putIfAbsent(method, line); }
    /** A method without a body: a mapper, a repository, or implemented elsewhere. */
    public static void declared(String owner, String name, int args, int file) { declared.add(List.of(owner, name, args, file)); }
    public static void problem(String text) { problems.add(text); }

    // --- while the project runs
    public static void enter(int method) {
        Now n = now.get();
        if (n.depth > 0) {
            int top = n.depth - 1, site = n.site[top];
            Method m = methodArray[method];
            Site s = site < 0 ? null : siteArray[site];
            boolean same = s != null && s.args == m.args && m.name.endsWith("." + s.name);
            edges.add(new Edge(n.file[top], n.line[top], n.method[top], method, same));
        }
        if (n.depth == n.method.length) {
            int size = n.depth * 2;
            n.method = Arrays.copyOf(n.method, size); n.line = Arrays.copyOf(n.line, size);
            n.file = Arrays.copyOf(n.file, size); n.site = Arrays.copyOf(n.site, size);
        }
        n.method[n.depth] = method; n.line[n.depth] = 0; n.site[n.depth] = -1; n.file[n.depth++] = methodArray[method].file;
    }
    /** Functions that ended with an exception are still on the list. */
    static void settle(Now n, int method) {
        int at = n.depth - 1;
        while (at >= 0 && n.method[at] != method) at--;
        if (at >= 0) n.depth = at + 1;
    }
    public static void line(int method, int file, int line) {
        Now n = now.get();
        settle(n, method);
        if (n.depth > 0) n.line[n.depth - 1] = line;
        long key = (long) file << 32 | line;
        if (n.known.add(key)) (n.request == null ? elsewhere : n.request).lines.add(key);
    }
    public static void call(int site) {
        Now n = now.get();
        if (n.depth == 0) return;
        int top = n.depth - 1;
        n.site[top] = site;
        outside.add(new Outside(n.file[top], n.line[top], n.method[top], site));
    }
    public static void exit(int method) {
        Now n = now.get();
        settle(n, method);
        if (n.depth > 0) n.depth--;
    }

    static final Set<String> FETCH = Set.of(
        "org.hibernate.collection.internal.AbstractPersistentCollection", "org.hibernate.collection.spi.AbstractPersistentCollection",
        "org.hibernate.proxy.AbstractLazyInitializer");
    public static void sql(String text) {
        Now n = now.get();
        if (n.request == null || text == null || n.busy) return;
        boolean fetched = StackWalker.getInstance().walk(s -> s.anyMatch(f -> FETCH.contains(f.getClassName())));
        n.request.sql.add(new Sql(text.length() > 20000 ? text.substring(0, 20000) : text, fetched));
    }

    // --- requests
    public static void requestIn(Object self, Object first) {
        Now n = now.get();
        if (n.requests++ > 0) return;
        n.request = new Served(); n.route = null; n.known.clear(); n.depth = 0;
    }
    public static void requestOut(Object self, Object first) {
        Now n = now.get();
        if (--n.requests > 0) return;
        try {
            flush(self);
            if (n.route != null) served.computeIfAbsent(n.route, k -> new Served()).add(n.request);
        } finally {
            n.request = null; n.known.clear(); n.depth = 0;
        }
    }
    /** A test in one transaction puts off what Hibernate has to write until
     *  the test ends. Outside a test the request ends with writing it. */
    static void flush(Object self) {
        if (!self.getClass().getName().endsWith(".MockMvc")) return;
        try {
            ClassLoader loader = self.getClass().getClassLoader();
            Class<?> sync = Class.forName("org.springframework.transaction.support.TransactionSynchronizationManager", false, loader);
            if (!Boolean.TRUE.equals(sync.getMethod("isActualTransactionActive").invoke(null))) return;
            for (Object holder : List.copyOf(((Map<?, ?>) sync.getMethod("getResourceMap").invoke(null)).values())) {
                if (!holder.getClass().getName().endsWith("orm.jpa.EntityManagerHolder")) continue;
                Object em = holder.getClass().getMethod("getEntityManager").invoke(holder);
                ask(em, "flush", null, null);
            }
        } catch (InvocationTargetException e) {
            problem("flush: " + e.getCause());
        } catch (ReflectiveOperationException | LinkageError e) {
            // No transactions here.
        }
    }
    public static void dispatchIn(Object servlet, Object request) {
        synchronized (seenServlets) { if (!seenServlets.add(servlet)) return; }
        try { routes(servlet); } catch (Exception e) { problem("routes: " + e); }
    }
    public static void dispatchOut(Object servlet, Object request) {
        Now n = now.get();
        if (n.request == null || n.route != null) return;
        try {
            Object route = ask(request, "getAttribute", String.class, "org.springframework.web.servlet.HandlerMapping.bestMatchingPattern");
            if (route != null) n.route = List.of((String) ask(request, "getMethod", null, null), before(servlet) + route);
        } catch (Exception e) { problem("dispatch: " + e); }
    }
    static Object ask(Object on, String name, Class<?> type, Object arg) throws ReflectiveOperationException {
        // Through a public class or interface: the object's own may be hidden.
        ArrayDeque<Class<?>> todo = new ArrayDeque<>(List.of(on.getClass()));
        while (!todo.isEmpty()) {
            Class<?> c = todo.poll();
            if (Modifier.isPublic(c.getModifiers()))
                try {
                    java.lang.reflect.Method m = type == null ? c.getMethod(name) : c.getMethod(name, type);
                    if (Modifier.isPublic(m.getDeclaringClass().getModifiers())) return type == null ? m.invoke(on) : m.invoke(on, arg);
                } catch (NoSuchMethodException | IllegalAccessException e) { /* the next one */ }
            if (c.getSuperclass() != null) todo.add(c.getSuperclass());
            todo.addAll(List.of(c.getInterfaces()));
        }
        throw new NoSuchMethodException(name);
    }
    static final Map<Object, String> prefixes = Collections.synchronizedMap(new IdentityHashMap<>());
    /** What the project's settings put before every address. MockMvc leaves it out. */
    static String before(Object servlet) throws ReflectiveOperationException {
        String had = prefixes.get(servlet);
        if (had != null) return had;
        Object context = ask(servlet, "getWebApplicationContext", null, null);
        Object env = ask(context, "getEnvironment", null, null);
        StringBuilder found = new StringBuilder();
        for (String key : List.of("server.servlet.context-path", "spring.mvc.servlet.path")) {
            Object value = ask(env, "getProperty", String.class, key);
            if (value != null) found.append(value.toString().replaceAll("/+$", ""));
        }
        prefixes.put(servlet, found.toString());
        return found.toString();
    }
    static void routes(Object servlet) throws Exception {
        List<?> mappings = (List<?>) ask(servlet, "getHandlerMappings", null, null);
        if (mappings == null) return;
        for (Object mapping : mappings) {
            Map<?, ?> found;
            try { found = (Map<?, ?>) ask(mapping, "getHandlerMethods", null, null); } catch (NoSuchMethodException e) { continue; }
            for (Map.Entry<?, ?> one : found.entrySet()) {
                Object info = one.getKey();
                if (!info.getClass().getName().endsWith(".RequestMappingInfo")) continue;
                List<String> how = new ArrayList<>();
                for (Object m : (Set<?>) ask(ask(info, "getMethodsCondition", null, null), "getMethods", null, null)) how.add(m.toString());
                if (how.isEmpty()) how.add("ANY");
                Collections.sort(how);
                Set<?> patterns;
                try { patterns = (Set<?>) ask(info, "getPatternValues", null, null); }
                catch (NoSuchMethodException e) { patterns = (Set<?>) ask(ask(info, "getPatternsCondition", null, null), "getPatterns", null, null); }
                Class<?> type = (Class<?>) ask(one.getValue(), "getBeanType", null, null);
                for (Object p : patterns) routes.add(List.of(how, before(servlet) + p, type.getName()));
            }
        }
    }

    // --- telling
    static void text(StringBuilder b, Object o) {
        if (o instanceof Collection<?> c) {
            b.append('[');
            boolean more = false;
            for (Object x : c) { if (more) b.append(','); more = true; text(b, x); }
            b.append(']');
        } else if (o instanceof Number || o instanceof Boolean) b.append(o);
        else if (o == null) b.append("null");
        else {
            b.append('"');
            for (char c : o.toString().toCharArray()) {
                if (c == '"' || c == '\\') b.append('\\').append(c);
                else if (c < ' ') b.append(String.format("\\u%04x", (int) c));
                else b.append(c);
            }
            b.append('"');
        }
    }
    static void write() {
        if (files.isEmpty()) return;
        try {
            StringBuilder b = new StringBuilder("{");
            List<Object> rows = new ArrayList<>();
            served.forEach((k, v) -> rows.add(k));
            part(b, "served", rows);
            served.forEach((k, v) -> v.sql.forEach(s -> rows.add(List.of(k, s.text, "", s.fetched))));
            part(b, "sql", rows);
            served.forEach((k, v) -> v.lines.forEach(l -> rows.add(List.of(k, files.get((int) (l >> 32)), l.intValue()))));
            elsewhere.lines.forEach(l -> rows.add(Arrays.asList(null, files.get((int) (l >> 32)), l.intValue())));
            part(b, "lines", rows);
            for (Edge e : edges) {
                Method to = methods.get(e.callee);
                rows.add(List.of(files.get(e.file), e.line, methods.get(e.caller).name, files.get(to.file), firsts.getOrDefault(e.callee, 0), to.name, e.direct));
            }
            part(b, "edges", rows);
            // Calls of methods without a body: no code of the project starts then.
            for (Outside o : outside) {
                Site s = sites.get(o.site);
                rows.add(List.of(files.get(o.file), o.line, methods.get(o.caller).name, s.owner, s.name, s.args));
            }
            part(b, "asked", rows);
            declared.forEach(d -> rows.add(List.of(d.get(0), d.get(1), d.get(2), files.get((Integer) d.get(3)))));
            part(b, "declared", rows);
            for (int i = 0; i < methods.size(); i++) {
                Method m = methods.get(i);
                rows.add(List.of(m.owner, m.name, m.args, files.get(m.file), firsts.getOrDefault(i, 0)));
            }
            part(b, "written", rows);
            rows.addAll(routes);
            part(b, "routes", rows);
            rows.addAll(problems);
            part(b, "problems", rows);
            b.setCharAt(b.length() - 1, '}');
            Files.writeString(Path.of(System.getenv("EV_OUT"), "java-" + ProcessHandle.current().pid() + "-" + System.nanoTime() + ".json"), b, StandardCharsets.UTF_8);
        } catch (Throwable e) { e.printStackTrace(); }
    }
    static void part(StringBuilder b, String name, List<Object> rows) {
        b.append('"').append(name).append("\":");
        text(b, rows);
        b.append(',');
        rows.clear();
    }
}
