//
// Provides two LLVM passes for runtime pointer-target observation
//
// exp-tag: Attaches unique !exp_site metadata IDs to all GlobalObjects,
//          AllocaInsts, heap-allocating CallBases, LoadInsts, StoreInsts.
//          These IDs are used to map static analysis results to runtime observations.
//
// exp-instr: Inserts runtime tracking calls using !exp_site IDs to record
//            observed (deref_site, alloc_site) pairs.
//            exp_runtime.cpp logs these pairs to $EXP_LOG_OUT.
//
// The instrumentation allows verification that static points-to analysis
// contains all dynamically observed pointer-target relationships
//

#include "llvm/IR/BasicBlock.h"
#include "llvm/IR/Constants.h"
#include "llvm/IR/DataLayout.h"
#include "llvm/IR/DerivedTypes.h"
#include "llvm/IR/Function.h"
#include "llvm/IR/GlobalVariable.h"
#include "llvm/IR/IRBuilder.h"
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/Metadata.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/PassManager.h"
#include "llvm/Passes/PassBuilder.h"
#include "llvm/Plugins/PassPlugin.h"
#include "llvm/Support/raw_ostream.h"
#include "llvm/Transforms/Utils/ModuleUtils.h"

#include <cstdint>
#include <string>
#include <unordered_set>
#include <vector>

using namespace llvm;

namespace {

enum class HeapAllocKind {
    None,
    MallocLike,
    CallocLike,
    ReallocLike,
    ReallocArr,
    AlignedLike,
    StrdupLike,
};

static HeapAllocKind classifyHeapAlloc(const Function *F) {
    if (!F)
        return HeapAllocKind::None;
    StringRef Name = F->getName();
    if (Name == "malloc" || Name == "valloc" || Name == "_Znwm" || Name == "_Znam" ||
        Name == "_ZnwmRKSt9nothrow_t" || Name == "_ZnamRKSt9nothrow_t" ||
        Name == "safe_malloc" || Name == "xmalloc" || Name == "zmalloc")
        return HeapAllocKind::MallocLike;
    if (Name == "calloc" || Name == "safe_calloc" || Name == "safecalloc" ||
        Name == "xcalloc")
        return HeapAllocKind::CallocLike;
    if (Name == "realloc" || Name == "mem_realloc" || Name == "safe_realloc" ||
        Name == "xrealloc")
        return HeapAllocKind::ReallocLike;
    if (Name == "reallocarray" || Name == "saferealloc")
        return HeapAllocKind::ReallocArr;
    if (Name == "aligned_alloc" || Name == "memalign" || Name == "_aligned_malloc")
        return HeapAllocKind::AlignedLike;
    if (Name == "strdup" || Name == "strndup")
        return HeapAllocKind::StrdupLike;
    return HeapAllocKind::None;
}

static bool isHeapFree(const Function *F) {
    if (!F)
        return false;
    StringRef Name = F->getName();
    return Name == "free" || Name == "cfree" || Name == "_ZdlPv" ||
           Name == "_ZdaPv" || Name == "_ZdlPvm" || Name == "_ZdaPvm";
}

static void setExpSiteId(GlobalObject &GO, uint32_t Id) {
    LLVMContext &Ctx = GO.getContext();
    auto *CI = ConstantInt::get(Type::getInt32Ty(Ctx), Id);
    GO.setMetadata("exp_site", MDNode::get(Ctx, ConstantAsMetadata::get(CI)));
}

static void setExpSiteId(Instruction &I, uint32_t Id) {
    LLVMContext &Ctx = I.getContext();
    auto *CI = ConstantInt::get(Type::getInt32Ty(Ctx), Id);
    I.setMetadata("exp_site", MDNode::get(Ctx, ConstantAsMetadata::get(CI)));
}

static uint32_t getExpSiteId(const Value *V) {
    const MDNode *MD = nullptr;
    if (const auto *I = dyn_cast<Instruction>(V))
        MD = I->getMetadata("exp_site");
    else if (const auto *GO = dyn_cast<GlobalObject>(V))
        MD = GO->getMetadata("exp_site");
    if (!MD || MD->getNumOperands() < 1)
        return 0;
    if (const auto *CMD = dyn_cast<ConstantAsMetadata>(MD->getOperand(0))) {
        if (const auto *CI = dyn_cast<ConstantInt>(CMD->getValue()))
            return static_cast<uint32_t>(CI->getZExtValue());
    }
    return 0;
}

struct ExpTagPass : public PassInfoMixin<ExpTagPass> {
    PreservedAnalyses run(Module &M, ModuleAnalysisManager &) {
        uint32_t NextId = 1;
        for (GlobalVariable &GV : M.globals()) {
            if (GV.getName().starts_with("llvm."))
                continue;
            setExpSiteId(GV, NextId++);
        }
        for (Function &F : M) {
            if (F.isIntrinsic() || F.getName().starts_with("__exp_"))
                continue;
            setExpSiteId(F, NextId++);
            if (F.isDeclaration())
                continue;
            for (Instruction &I : instructions(F)) {
                if (isa<AllocaInst>(I) || isa<LoadInst>(I) || isa<StoreInst>(I)) {
                    setExpSiteId(I, NextId++);
                } else if (auto *CB = dyn_cast<CallBase>(&I)) {
                    const Function *Callee = CB->getCalledFunction();
                    if (classifyHeapAlloc(Callee) != HeapAllocKind::None &&
                        CB->getType()->isPointerTy()) {
                        setExpSiteId(I, NextId++);
                    }
                }
            }
        }
        return PreservedAnalyses::none();
    }
};

struct ExpInstrPass : public PassInfoMixin<ExpInstrPass> {
    PreservedAnalyses run(Module &M, ModuleAnalysisManager &) {
        LLVMContext &Ctx = M.getContext();
        const DataLayout &DL = M.getDataLayout();
        Type *VoidTy = Type::getVoidTy(Ctx);
        Type *PtrTy = PointerType::getUnqual(Ctx);
        Type *I32Ty = Type::getInt32Ty(Ctx);
        Type *I64Ty = Type::getInt64Ty(Ctx);
        FunctionCallee RegGlobalFn = M.getOrInsertFunction(
            "__exp_reg_global",
            FunctionType::get(VoidTy, {PtrTy, I64Ty, I32Ty}, false));
        FunctionCallee EnterFrameFn = M.getOrInsertFunction(
            "__exp_enter_frame",
            FunctionType::get(I64Ty, {}, false));
        FunctionCallee LeaveFrameFn = M.getOrInsertFunction(
            "__exp_leave_frame",
            FunctionType::get(VoidTy, {I64Ty}, false));
        FunctionCallee RegAllocaFn = M.getOrInsertFunction(
            "__exp_reg_alloca",
            FunctionType::get(VoidTy, {PtrTy, I64Ty, I32Ty, I64Ty}, false));
        FunctionCallee RegHeapFn = M.getOrInsertFunction(
            "__exp_reg_heap",
            FunctionType::get(VoidTy, {PtrTy, I64Ty, I32Ty}, false));
        FunctionCallee RegReallocFn = M.getOrInsertFunction(
            "__exp_reg_realloc",
            FunctionType::get(VoidTy, {PtrTy, PtrTy, I64Ty, I32Ty}, false));
        FunctionCallee RegStrdupFn = M.getOrInsertFunction(
            "__exp_reg_strdup",
            FunctionType::get(VoidTy, {PtrTy, I32Ty}, false));
        FunctionCallee UnregHeapFn = M.getOrInsertFunction(
            "__exp_unreg_heap",
            FunctionType::get(VoidTy, {PtrTy}, false));
        FunctionCallee DerefFn = M.getOrInsertFunction(
            "__exp_deref",
            FunctionType::get(VoidTy, {PtrTy, I32Ty}, false));

        // register globals in a global constructor.
        Function *InitFn = Function::Create(FunctionType::get(VoidTy, false), GlobalValue::InternalLinkage, "__exp_init_globals", &M);
        BasicBlock *InitBB = BasicBlock::Create(Ctx, "entry", InitFn);
        IRBuilder<> InitB(InitBB);
        for (GlobalVariable &GV : M.globals()) {
            if (GV.getName().starts_with("llvm.") || GV.getName().starts_with("__exp_"))
                continue;
            uint32_t SiteId = getExpSiteId(&GV);
            if (SiteId == 0 || GV.isThreadLocal() || GV.hasExternalWeakLinkage())
                continue;
            if (!GV.getValueType()->isSized())
                continue;
            uint64_t Sz = DL.getTypeAllocSize(GV.getValueType()).getFixedValue();
            if (Sz == 0)
                Sz = 1;
            InitB.CreateCall(RegGlobalFn, {&GV, ConstantInt::get(I64Ty, Sz), ConstantInt::get(I32Ty, SiteId) });
        }
        InitB.CreateRetVoid();
        appendToGlobalCtors(M, InitFn, 0);

        // Instrument functions.
        for (Function &F : M) {
            if (F.isDeclaration() || F.isIntrinsic() || F.getName().starts_with("__exp_"))
                continue;
            std::vector<AllocaInst *> Allocas;
            std::vector<LoadInst *> Loads;
            std::vector<StoreInst *> Stores;
            std::vector<CallBase *> HeapAllocs;
            std::vector<CallBase *> HeapFrees;
            std::vector<Instruction *> Exits;
            for (Instruction &I : instructions(F)) {
                if (auto *AI = dyn_cast<AllocaInst>(&I)) {
                    if (getExpSiteId(AI) != 0)
                        Allocas.push_back(AI);
                } else if (auto *LI = dyn_cast<LoadInst>(&I)) {
                    if (getExpSiteId(LI) != 0)
                        Loads.push_back(LI);
                } else if (auto *SI = dyn_cast<StoreInst>(&I)) {
                    if (getExpSiteId(SI) != 0)
                        Stores.push_back(SI);
                } else if (auto *CB = dyn_cast<CallBase>(&I)) {
                    const Function *Callee = CB->getCalledFunction();
                    if (getExpSiteId(CB) != 0 &&
                        classifyHeapAlloc(Callee) != HeapAllocKind::None) {
                        HeapAllocs.push_back(CB);
                    } else if (isHeapFree(Callee)) {
                        HeapFrees.push_back(CB);
                    }
                } else if (isa<ReturnInst>(I) || isa<ResumeInst>(I)) {
                    Exits.push_back(&I);
                }
            }

            // Stack frame tracking for allocas.
            if (!Allocas.empty()) {
                BasicBlock &Entry = F.getEntryBlock();
                BasicBlock::iterator AfterStaticAllocas = Entry.getFirstInsertionPt();
                std::unordered_set<AllocaInst *> StaticSet;
                while (AfterStaticAllocas != Entry.end() &&
                       isa<AllocaInst>(&*AfterStaticAllocas)) {
                    if (auto *AI = dyn_cast<AllocaInst>(&*AfterStaticAllocas)) {
                        if (getExpSiteId(AI) != 0)
                            StaticSet.insert(AI);
                    }
                    ++AfterStaticAllocas;
                }

                IRBuilder<> EntryB(&Entry, AfterStaticAllocas);
                Value *FrameId = EntryB.CreateCall(EnterFrameFn, {}, "exp.fid");

                auto emitAllocaSize = [&](IRBuilder<> &B, AllocaInst *AI) -> Value * {
                    uint64_t ElemSz = DL.getTypeAllocSize(AI->getAllocatedType()).getFixedValue();
                    if (ElemSz == 0)
                        ElemSz = 1;
                    Value *SzVal = ConstantInt::get(I64Ty, ElemSz);
                    if (AI->isArrayAllocation()) {
                        Value *ArrSz = B.CreateZExtOrTrunc(AI->getArraySize(), I64Ty);
                        SzVal = B.CreateMul(SzVal, ArrSz);
                    }
                    return SzVal;
                };

                for (AllocaInst *AI : Allocas) {
                    uint32_t SiteId = getExpSiteId(AI);
                    if (StaticSet.count(AI)) {
                        Value *SzVal = emitAllocaSize(EntryB, AI);
                        EntryB.CreateCall(RegAllocaFn, {
                            AI, SzVal, ConstantInt::get(I32Ty, SiteId), FrameId
                        });
                    } else {
                        BasicBlock::iterator NextIt = std::next(AI->getIterator());
                        IRBuilder<> DynB(AI->getParent(), NextIt);
                        Value *SzVal = emitAllocaSize(DynB, AI);
                        DynB.CreateCall(RegAllocaFn, {
                            AI, SzVal, ConstantInt::get(I32Ty, SiteId), FrameId
                        });
                    }
                }

                for (Instruction *ExitInst : Exits) {
                    Instruction *InsertPt = ExitInst;
                    if (auto *RI = dyn_cast<ReturnInst>(ExitInst)) {
                        if (Instruction *Prev = RI->getPrevNode()) {
                            if (auto *CI = dyn_cast<CallInst>(Prev)) {
                                if (CI->isMustTailCall())
                                    InsertPt = CI;
                            }
                        }
                    }
                    IRBuilder<> ExitB(InsertPt);
                    ExitB.CreateCall(LeaveFrameFn, {FrameId});
                }
            }

            // Heap frees
            for (CallBase *CB : HeapFrees) {
                if (CB->arg_size() < 1 || !CB->getArgOperand(0)->getType()->isPointerTy())
                    continue;
                IRBuilder<> B(CB);
                B.CreateCall(UnregHeapFn, {CB->getArgOperand(0)});
            }

            // Heap allocations
            for (CallBase *CB : HeapAllocs) {
                uint32_t SiteId = getExpSiteId(CB);
                HeapAllocKind Kind = classifyHeapAlloc(CB->getCalledFunction());
                BasicBlock::iterator InsertBBIt;
                BasicBlock *InsertBB = nullptr;
                if (auto *II = dyn_cast<InvokeInst>(CB)) {
                    InsertBB = II->getNormalDest();
                    InsertBBIt = InsertBB->getFirstInsertionPt();
                } else {
                    InsertBB = CB->getParent();
                    InsertBBIt = std::next(CB->getIterator());
                }
                IRBuilder<> B(InsertBB, InsertBBIt);

                auto toI64 = [&](Value *V) -> Value * {
                    return B.CreateZExtOrTrunc(V, I64Ty);
                };
                switch (Kind) {
                case HeapAllocKind::MallocLike:
                    if (CB->arg_size() >= 1) {
                        B.CreateCall(RegHeapFn, {
                            CB, toI64(CB->getArgOperand(0)), ConstantInt::get(I32Ty, SiteId)
                        });
                    }
                    break;
                case HeapAllocKind::CallocLike:
                    if (CB->arg_size() >= 2) {
                        Value *Sz = B.CreateMul(toI64(CB->getArgOperand(0)),
                                                toI64(CB->getArgOperand(1)));
                        B.CreateCall(RegHeapFn, {
                            CB, Sz, ConstantInt::get(I32Ty, SiteId)
                        });
                    }
                    break;
                case HeapAllocKind::ReallocLike:
                    if (CB->arg_size() >= 2) {
                        B.CreateCall(RegReallocFn, {
                            CB->getArgOperand(0), CB, toI64(CB->getArgOperand(1)),
                            ConstantInt::get(I32Ty, SiteId)
                        });
                    }
                    break;
                case HeapAllocKind::ReallocArr:
                    if (CB->arg_size() >= 3) {
                        Value *Sz = B.CreateMul(toI64(CB->getArgOperand(1)),
                                                toI64(CB->getArgOperand(2)));
                        B.CreateCall(RegReallocFn, {
                            CB->getArgOperand(0), CB, Sz,
                            ConstantInt::get(I32Ty, SiteId)
                        });
                    }
                    break;
                case HeapAllocKind::AlignedLike:
                    if (CB->arg_size() >= 2) {
                        B.CreateCall(RegHeapFn, {
                            CB, toI64(CB->getArgOperand(1)), ConstantInt::get(I32Ty, SiteId)
                        });
                    }
                    break;
                case HeapAllocKind::StrdupLike:
                    B.CreateCall(RegStrdupFn, {
                        CB, ConstantInt::get(I32Ty, SiteId)
                    });
                    break;
                case HeapAllocKind::None:
                    break;
                }
            }

            // loads and stores
            for (LoadInst *LI : Loads) {
                IRBuilder<> B(LI);
                B.CreateCall(DerefFn, {LI->getPointerOperand(), ConstantInt::get(I32Ty, getExpSiteId(LI)) });
            }
            for (StoreInst *SI : Stores) {
                IRBuilder<> B(SI);
                B.CreateCall(DerefFn, {SI->getPointerOperand(), ConstantInt::get(I32Ty, getExpSiteId(SI)) });
            }
        }

        return PreservedAnalyses::none();
    }
};

} // namespace ends

extern "C" LLVM_ATTRIBUTE_WEAK ::llvm::PassPluginLibraryInfo
llvmGetPassPluginInfo() {
    return {
        LLVM_PLUGIN_API_VERSION, "ExpInstrPlugin", LLVM_VERSION_STRING,
        [](PassBuilder &PB) {
            PB.registerPipelineParsingCallback(
                [](StringRef Name, ModulePassManager &MPM,
                   ArrayRef<PassBuilder::PipelineElement>) {
                    if (Name == "exp-tag") {
                        MPM.addPass(ExpTagPass());
                        return true;
                    }
                    if (Name == "exp-instr") {
                        MPM.addPass(ExpInstrPass());
                        return true;
                    }
                    return false;
                });
        }
    };
}
