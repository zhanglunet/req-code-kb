import java.io.*;
import java.lang.instrument.*;
import java.nio.file.*;
import java.security.ProtectionDomain;
import java.util.*;
import java.util.jar.*;
import java.util.regex.Pattern;
import java.util.stream.Stream;
import jdk.internal.org.objectweb.asm.*;

/** Records what really happens while a Java project's own tests run, like
 *  evtrace.py does for Python. Knows nothing about reqkb.
 *
 *  Loaded with -javaagent. Repository code is what has a source file under
 *  $EV_ROOT that is not a test. Uses the bytecode library inside the JDK, so
 *  there is nothing to download; that library exists up to JDK 23. */
public final class EvAgent {
    static final Pattern TEST = Pattern.compile("(^|/)(test|tests|testFixtures|integrationTest|it)/|(^|/)(target|build|node_modules)/");
    static final Pattern DRIVER = Pattern.compile(
        "(org/h2/jdbc/Jdbc|com/mysql/(cj/)?jdbc/|org/postgresql/jdbc/Pg|org/hsqldb/jdbc/JDBC|org/mariadb/jdbc/|org/sqlite/|org/apache/derby/).*");

    public static void premain(String args, Instrumentation inst) throws Exception {
        Path root = Path.of(System.getenv("EV_ROOT")).toRealPath();
        Map<String, List<String>> sources = new HashMap<>();
        try (Stream<Path> all = Files.walk(root)) {
            for (Path p : (Iterable<Path>) all::iterator) {
                String at = root.relativize(p).toString();
                if (at.endsWith(".java") && !TEST.matcher(at).find())
                    sources.computeIfAbsent(p.getFileName().toString(), k -> new ArrayList<>()).add(at);
            }
        }
        // What the recorded classes call has to be visible to every class loader.
        Path jar = Files.createTempFile("ev", ".jar");
        jar.toFile().deleteOnExit();
        try (JarOutputStream out = new JarOutputStream(Files.newOutputStream(jar));
             JarFile self = new JarFile(new File(EvAgent.class.getProtectionDomain().getCodeSource().getLocation().toURI()))) {
            for (JarEntry e : Collections.list(self.entries()))
                if (e.getName().startsWith("evrun/")) {
                    out.putNextEntry(new JarEntry(e.getName()));
                    self.getInputStream(e).transferTo(out);
                }
        }
        inst.appendToBootstrapClassLoaderSearch(new JarFile(jar.toFile()));
        Module base = Object.class.getModule(), mine = EvAgent.class.getModule();
        inst.redefineModule(base, Set.of(), Map.of("jdk.internal.org.objectweb.asm", Set.of(mine)), Map.of(), Set.of(), Map.of());
        inst.addTransformer(new Recorder(sources));
    }
}

final class Recorder implements ClassFileTransformer {
    final Map<String, List<String>> sources;
    Recorder(Map<String, List<String>> sources) { this.sources = sources; }

    @Override
    public byte[] transform(ClassLoader loader, String name, Class<?> was, ProtectionDomain domain, byte[] code) {
        if (name == null || loader == null || was != null || name.startsWith("evrun/")) return null;
        try {
            Map<String, String> around = Hooks.of(name);
            if (around != null) return hook(code, around);
            if (EvAgent.DRIVER.matcher(name).matches()) return driver(code);
            ClassReader in = new ClassReader(code);
            String[] file = {null};
            in.accept(new ClassVisitor(Opcodes.ASM9) {
                @Override public void visitSource(String source, String debug) { file[0] = source; }
            }, ClassReader.SKIP_CODE | ClassReader.SKIP_FRAMES);
            String path = file[0] == null ? null : path(name, file[0], domain);
            return path == null ? null : project(in, name, path);
        } catch (Throwable e) {
            evrun.Ev.problem(name + ": " + e);
            return null;
        }
    }

    /** The source file of a class of the project, or null. */
    String path(String name, String file, ProtectionDomain domain) {
        List<String> found = sources.get(file);
        if (found == null) return null;
        int cut = name.lastIndexOf('/');
        String tail = cut < 0 ? "/" + file : "/" + name.substring(0, cut + 1) + file;
        String from = domain == null || domain.getCodeSource() == null ? "" : String.valueOf(domain.getCodeSource().getLocation());
        String best = null;
        for (String at : found) {
            if (!("/" + at).endsWith(tail)) continue;
            int src = at.indexOf("/src/");
            // Two modules may have the same class: the one it was loaded from.
            if (best == null || src > 0 && from.contains("/" + at.substring(0, src) + "/")) best = at;
        }
        return best;
    }

    static byte[] project(ClassReader in, String name, String path) {
        ClassWriter out = new ClassWriter(in, ClassWriter.COMPUTE_MAXS);
        int file = evrun.Ev.file(path);
        String simple = name.substring(name.lastIndexOf('/') + 1).replace('$', '.');
        boolean[] isInterface = {false};
        in.accept(new ClassVisitor(Opcodes.ASM9, out) {
            @Override public void visit(int v, int access, String n, String s, String up, String[] ifs) {
                isInterface[0] = (access & Opcodes.ACC_INTERFACE) != 0;
                super.visit(v, access, n, s, up, ifs);
            }
            @Override public MethodVisitor visitMethod(int access, String m, String desc, String sig, String[] ex) {
                MethodVisitor to = super.visitMethod(access, m, desc, sig, ex);
                boolean lambda = m.startsWith("lambda$");
                if ((access & Opcodes.ACC_ABSTRACT) != 0) {
                    evrun.Ev.declared(name, m, Type.getArgumentTypes(desc).length, file);
                    return to;
                }
                if ((access & Opcodes.ACC_NATIVE) != 0 || m.equals("<clinit>")) return to;
                if ((access & (Opcodes.ACC_BRIDGE | Opcodes.ACC_SYNTHETIC)) != 0 && !lambda) return to;
                int id = evrun.Ev.method(file, simple + "." + (lambda ? "<lambda>" : m), Type.getArgumentTypes(desc).length, name);
                return new Lines(to, id, file);
            }
        }, 0);
        return out.toByteArray();
    }

    /** Tells the runtime of each start, line, call and return. */
    static final class Lines extends MethodVisitor {
        final int id, file;
        int line = -1, last = -1;
        final Set<Label> handlers = new HashSet<>();
        Lines(MethodVisitor to, int id, int file) { super(Opcodes.ASM9, to); this.id = id; this.file = file; }

        void say(String what, int... numbers) {
            for (int n : numbers) super.visitLdcInsn(n);
            super.visitMethodInsn(Opcodes.INVOKESTATIC, "evrun/Ev", what, "(" + "I".repeat(numbers.length) + ")V", false);
        }
        /** After the frames of this place, which visitLineNumber is not. */
        void flush() {
            if (line >= 0) { int n = line; line = -1; say("line", id, file, n); }
        }
        @Override public void visitCode() { super.visitCode(); say("enter", id); }
        @Override public void visitLineNumber(int n, Label at) {
            super.visitLineNumber(n, at);
            line = last = n;
            evrun.Ev.first(id, n);
        }
        @Override public void visitTryCatchBlock(Label from, Label to, Label handler, String type) {
            super.visitTryCatchBlock(from, to, handler, type);
            handlers.add(handler);
        }
        /** The compiler gives the start of a catch no line of its own, and
         *  what threw is still on the list of running functions. */
        @Override public void visitLabel(Label at) {
            super.visitLabel(at);
            if (handlers.contains(at)) line = last;
        }
        @Override public void visitInsn(int op) {
            flush();
            if (op >= Opcodes.IRETURN && op <= Opcodes.RETURN) say("exit", id);
            super.visitInsn(op);
        }
        @Override public void visitIntInsn(int op, int n) { flush(); super.visitIntInsn(op, n); }
        @Override public void visitVarInsn(int op, int n) { flush(); super.visitVarInsn(op, n); }
        @Override public void visitTypeInsn(int op, String type) {
            if (op == Opcodes.NEW) { super.visitTypeInsn(op, type); flush(); }  // frames name the place of a NEW
            else { flush(); super.visitTypeInsn(op, type); }
        }
        @Override public void visitFieldInsn(int op, String o, String n, String d) { flush(); super.visitFieldInsn(op, o, n, d); }
        @Override public void visitMethodInsn(int op, String owner, String n, String d, boolean itf) {
            flush();
            if (!owner.startsWith("[")) say("call", evrun.Ev.site(owner, n, Type.getArgumentTypes(d).length));
            super.visitMethodInsn(op, owner, n, d, itf);
        }
        @Override public void visitInvokeDynamicInsn(String n, String d, Handle h, Object... args) {
            flush();
            super.visitInvokeDynamicInsn(n, d, h, args);
        }
        @Override public void visitJumpInsn(int op, Label to) { flush(); super.visitJumpInsn(op, to); }
        @Override public void visitLdcInsn(Object value) { flush(); super.visitLdcInsn(value); }
        @Override public void visitIincInsn(int v, int by) { flush(); super.visitIincInsn(v, by); }
        @Override public void visitTableSwitchInsn(int a, int b, Label d, Label... l) { flush(); super.visitTableSwitchInsn(a, b, d, l); }
        @Override public void visitLookupSwitchInsn(Label d, int[] k, Label[] l) { flush(); super.visitLookupSwitchInsn(d, k, l); }
        @Override public void visitMultiANewArrayInsn(String d, int n) { flush(); super.visitMultiANewArrayInsn(d, n); }
    }

    /** SQL text given to a database driver, whatever library sent it. */
    static byte[] driver(byte[] code) {
        ClassReader in = new ClassReader(code);
        ClassWriter out = new ClassWriter(in, ClassWriter.COMPUTE_MAXS);
        in.accept(new ClassVisitor(Opcodes.ASM9, out) {
            @Override public MethodVisitor visitMethod(int access, String m, String desc, String sig, String[] ex) {
                MethodVisitor to = super.visitMethod(access, m, desc, sig, ex);
                if ((access & (Opcodes.ACC_ABSTRACT | Opcodes.ACC_STATIC | Opcodes.ACC_NATIVE)) != 0 || (access & Opcodes.ACC_PUBLIC) == 0
                    || !desc.startsWith("(Ljava/lang/String;")
                    || !(m.startsWith("prepare") || m.startsWith("execute") || m.equals("addBatch"))) return to;
                return new MethodVisitor(Opcodes.ASM9, to) {
                    @Override public void visitCode() {
                        super.visitCode();
                        super.visitVarInsn(Opcodes.ALOAD, 1);
                        super.visitMethodInsn(Opcodes.INVOKESTATIC, "evrun/Ev", "sql", "(Ljava/lang/String;)V", false);
                    }
                };
            }
        }, 0);
        return out.toByteArray();
    }

    /** Renames a method and puts one around it that always tells of its end. */
    static byte[] hook(byte[] code, Map<String, String> around) {
        ClassReader in = new ClassReader(code);
        ClassWriter out = new ClassWriter(in, ClassWriter.COMPUTE_MAXS);
        in.accept(new ClassVisitor(Opcodes.ASM9, out) {
            String owner;
            @Override public void visit(int v, int a, String n, String s, String up, String[] ifs) { owner = n; super.visit(v, a, n, s, up, ifs); }
            @Override public MethodVisitor visitMethod(int access, String m, String desc, String sig, String[] ex) {
                String kind = around.get(m);
                if (kind == null || !Hooks.fits(kind, desc) || (access & Opcodes.ACC_STATIC) != 0) return super.visitMethod(access, m, desc, sig, ex);
                MethodVisitor w = super.visitMethod(access, m, desc, sig, ex);
                Type[] args = Type.getArgumentTypes(desc);
                Type back = Type.getReturnType(desc);
                Object[] locals = new Object[args.length + 1];
                locals[0] = owner;
                for (int i = 0; i < args.length; i++) locals[i + 1] = args[i].getInternalName();
                Label start = new Label(), end = new Label(), bad = new Label();
                w.visitCode();
                w.visitTryCatchBlock(start, end, bad, null);
                tell(w, kind + "In", args.length);
                w.visitLabel(start);
                for (int i = 0; i <= args.length; i++) w.visitVarInsn(Opcodes.ALOAD, i);
                w.visitMethodInsn(Opcodes.INVOKESPECIAL, owner, "ev$" + m, desc, false);
                w.visitLabel(end);
                tell(w, kind + "Out", args.length);
                w.visitInsn(back.getOpcode(Opcodes.IRETURN));
                w.visitLabel(bad);
                w.visitFrame(Opcodes.F_NEW, locals.length, locals, 1, new Object[]{"java/lang/Throwable"});
                tell(w, kind + "Out", args.length);
                w.visitInsn(Opcodes.ATHROW);
                w.visitMaxs(0, 0);
                w.visitEnd();
                return super.visitMethod(Opcodes.ACC_PRIVATE, "ev$" + m, desc, sig, ex);
            }
            void tell(MethodVisitor w, String what, int args) {
                w.visitVarInsn(Opcodes.ALOAD, 0);
                w.visitVarInsn(Opcodes.ALOAD, args > 0 ? 1 : 0);
                w.visitMethodInsn(Opcodes.INVOKESTATIC, "evrun/Ev", what, "(Ljava/lang/Object;Ljava/lang/Object;)V", false);
            }
        }, ClassReader.EXPAND_FRAMES);
        return out.toByteArray();
    }
}

/** Where a request starts and ends, and where Spring has found its handler. */
final class Hooks {
    static Map<String, String> of(String name) {
        return switch (name) {
            case "org/springframework/test/web/servlet/MockMvc" -> Map.of("perform", "request");
            case "org/apache/catalina/core/StandardWrapperValve" -> Map.of("invoke", "request");
            case "jakarta/servlet/http/HttpServlet", "javax/servlet/http/HttpServlet" -> Map.of("service", "request");
            case "org/springframework/web/servlet/DispatcherServlet" -> Map.of("doDispatch", "dispatch");
            default -> null;
        };
    }
    /** HttpServlet has two methods named service; one of each is enough. */
    static boolean fits(String kind, String desc) {
        return !desc.contains("servlet/http/HttpServletRequest;Ljakarta/servlet/http/HttpServletResponse;)V") && !desc.contains("servlet/http/HttpServletRequest;Ljavax/servlet/http/HttpServletResponse;)V")
            || kind.equals("dispatch");
    }
}
