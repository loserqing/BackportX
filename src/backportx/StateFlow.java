import java.nio.file.*;
import java.util.*;
import org.objectweb.asm.*;
import org.objectweb.asm.tree.*;
import org.objectweb.asm.tree.analysis.*;

// Inspect compiled class files without loading application classes.
public final class StateFlow implements Opcodes {
    static class Flow extends Analyzer<SourceValue> {
        int normal, exceptional;
        Flow() { super(new SourceInterpreter()); }
        protected void newControlFlowEdge(int from, int to) { normal++; }
        protected boolean newControlFlowExceptionEdge(int from, int to) {
            exceptional++;
            return true;
        }
    }
    static ClassNode read(Path path) throws Exception {
        var node = new ClassNode();
        new ClassReader(Files.readAllBytes(path)).accept(node,ClassReader.SKIP_DEBUG|ClassReader.SKIP_FRAMES);
        return node;
    }
    static Map<String,ClassNode> classes(Path root) throws Exception {
        Map<String,ClassNode> result = new TreeMap<>();
        try (var files=Files.walk(root)) {
            for (var p:files.filter(f->f.toString().endsWith(".class")).sorted().toList()) {
                var c=read(p);
                if (result.put(c.name,c)!=null) throw new IllegalArgumentException("duplicate class");
            }
        }
        return result;
    }
    static AbstractInsnNode source(SourceValue v) {
        return v.insns.size()==1 ? v.insns.iterator().next() : null;
    }
    static boolean self(SourceValue v) {
        return source(v) instanceof VarInsnNode a && a.getOpcode()==ALOAD && a.var==0;
    }
    static boolean descendant(Map<String,ClassNode> all, ClassNode c, String owner) {
        var seen = new HashSet<String>();
        while (c!=null && seen.add(c.name)) {
            if (c.name.equals(owner)) return true;
            c=all.get(c.superName);
        }
        return false;
    }
    static void inspect(String stage, ClassNode c, MethodNode m, String owner, String field,
                        String getter, boolean parent) throws Exception {
        var flow = new Flow();
        var frames=flow.analyze(c.name,m);
        List<AbstractInsnNode> ops=new ArrayList<>();
        for (var n:m.instructions) if(n.getOpcode()>=0) ops.add(n);
        int writes=0, exits=0, delegates=0;
        boolean terminal=false, reads=false;
        var calls=new ArrayList<String>();
        for (var n:ops) {
            int op=n.getOpcode();
            var frame=frames[m.instructions.indexOf(n)];
            if (frame==null) throw new IllegalStateException("unreachable instructions");
            if (op>=IRETURN && op<=RETURN) exits++;
            if (n instanceof MethodInsnNode x) {
                calls.add(x.owner+"."+x.name+x.desc);
                if (!parent && op==INVOKESPECIAL && x.owner.equals(c.superName) &&
                    x.name.equals(m.name) && x.desc.equals("()V") &&
                    self(frame.getStack(frame.getStackSize()-1))) delegates++;
            }
            if (n instanceof FieldInsnNode f && f.owner.equals(owner) && f.name.equals(field)) {
                if (op==GETFIELD && self(frame.getStack(frame.getStackSize()-1))) reads=true;
                if (op!=PUTFIELD) continue;
                writes++;
                int top=frame.getStackSize()-1;
                terminal=top==1 && self(frame.getStack(top-1)) && source(frame.getStack(top))!=null &&
                    source(frame.getStack(top)).getOpcode()==ICONST_1 &&
                    n==ops.get(ops.size()-2) && ops.get(ops.size()-1).getOpcode()==RETURN;
            }
        }
        String role="METHOD";
        if (writes!=0) {
            boolean straight=flow.normal==m.instructions.size()-1 && flow.exceptional==0 &&
                ops.stream().noneMatch(x->x instanceof JumpInsnNode || x instanceof TableSwitchInsnNode ||
                    x instanceof LookupSwitchInsnNode || x.getOpcode()==ATHROW);
            role=writes==1 && terminal && straight && exits==1 && m.desc.equals("()V") &&
                !m.name.startsWith("<") && (m.access&ACC_STATIC)==0 ? "NORMAL_TAIL" : "UNSUPPORTED_WRITE";
        } else if (parent && m.name.equals(getter) && m.desc.equals("()Z")) {
            role=reads && ops.size()==3 && ops.get(2).getOpcode()==IRETURN ? "GETTER" : "UNSUPPORTED_READ";
        } else if (parent && reads) role="OTHER_READ";
        boolean consumer=calls.contains(owner+"."+getter+"()Z");
        if (role.equals("METHOD") && !consumer && !m.desc.startsWith("()")) return;
        System.out.printf("FLOW\t%s\t%s\t%s\t%s\t%s\t%d\t%d\t%d\t%d\t%s\t%s%n",
            stage,c.name,m.name,m.desc,role,flow.normal,flow.exceptional,exits,delegates,
            consumer?"reads":"-",String.join(",",calls));
    }
    public static void main(String[] args) throws Exception {
        String owner=args[3],field=args[4],getter=args[5];
        var base=classes(Path.of(args[0]));
        var upstream=classes(Path.of(args[1]));
        var overlay=classes(Path.of(args[2]));
        var merged=new TreeMap<>(base);
        merged.putAll(overlay);
        for (var stage:List.of("old","upstream","variant")) {
            var map=stage.equals("old") ? base : stage.equals("upstream") ? upstream : merged;
            var cls=Objects.requireNonNull(map.get(owner));
            String state="ABSENT";
            for (var f:cls.fields) if(f.name.equals(field))
                state=f.access==ACC_PRIVATE && f.desc.equals("Z") && f.value==null ? "BOOLEAN" : "UNSUPPORTED";
            System.out.printf("STATE\t%s\t%s%n",stage,state);
            for (var c:map.values()) {
                if (!descendant(map,c,owner)) continue;
                boolean parent=c.name.equals(owner);
                for (var m:c.methods) {
                    if ((m.access&(ACC_ABSTRACT|ACC_NATIVE))!=0) continue;
                    if (!parent && (!m.desc.equals("()V") || m.name.startsWith("<"))) continue;
                    if (!parent && !overlay.containsKey(c.name)) {
                        if (stage.equals("variant")) System.out.printf("OUTSIDE\t%s\t%s%n",c.name,m.name);
                        continue;
                    }
                    inspect(stage,c,m,owner,field,getter,parent);
                }
            }
        }
    }
}
